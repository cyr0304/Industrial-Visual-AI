"""IVA dual-volume admission prototype. Pure policy; no filesystem or process side effects."""
from dataclasses import dataclass
from enum import Enum
import math
from threading import RLock
from typing import Callable

GIB=1<<30
C_WARN=25*GIB
D_WARN=36*GIB
D_KEEP=32*GIB


class Pressure(str,Enum):
    NORMAL="NORMAL"
    WARNING="WARNING"
    CRITICAL="CRITICAL"
    UNKNOWN="UNKNOWN"


class Lane(str,Enum):
    CAD="CAD"
    VIDEO="VIDEO"


class Admission(str,Enum):
    ACCEPT="ACCEPT"
    WARNING="RESOURCE_WARNING"
    REJECT="RESOURCE_REJECT"


def _integer_bytes(value):
    if type(value) is not int or value<0:
        raise ValueError("Expected a nonnegative integer byte count")
    return value


@dataclass(frozen=True)
class Bytes:
    c: int=0
    d: int=0

    def __post_init__(self):
        _integer_bytes(self.c)
        _integer_bytes(self.d)

    def __add__(self,other):
        return Bytes(self.c+other.c,self.d+other.d)

    def remaining(self,spent):
        return Bytes(max(0,self.c-spent.c),max(0,self.d-spent.d))


@dataclass(frozen=True)
class Sample:
    c_free: int
    d_free: int
    at: float  # monotonic probe start, not wall time

    def __post_init__(self):
        _integer_bytes(self.c_free)
        _integer_bytes(self.d_free)
        if type(self.at) not in (int,float) or not math.isfinite(self.at) or self.at<0:
            raise ValueError("Invalid monotonic sampling time")


@dataclass(frozen=True)
class Status:
    sample: Sample|None
    c: Pressure
    d: Pressure
    c_falling: bool|None
    reserved: Bytes


@dataclass(frozen=True)
class Lease:
    job: str
    lane: Lane
    epoch: int
    forecast: Bytes


@dataclass(frozen=True)
class Decision:
    code: Admission
    reason: str
    status: Status
    projected_c: int|None=None
    projected_d: int|None=None
    lease: Lease|None=None


@dataclass(frozen=True)
class JobHealth:
    host_pressure: Status
    local_budget_ok: bool
    publish_eligible_on_budget_only: bool
    running_code: str
    remaining: Bytes


@dataclass
class _Active:
    lease: Lease
    charged: Bytes=Bytes()
    exceeded: bool=False


class DualDiskBudget:
    """All participating worker starts are interlocked inside one controller.

    The probe is called and summed with live remaining reservations under the same
    lock. Forecast is a conservative maximum *additional* allocation from admission.
    Credit is optional, and only note_owned_allocation() may reduce reservations.
    No health notification stops a process; protect a bounded safe stage in flight.
    """

    def __init__(self,probe: Callable[[],Sample], *, falling_equal_window_seconds=3.0):
        if (type(falling_equal_window_seconds) not in (float,int)
            or not math.isfinite(falling_equal_window_seconds) or falling_equal_window_seconds<0):
            raise ValueError("Invalid trend debounce interval")
        self._probe=probe
        self._hold=RLock()
        self._window=falling_equal_window_seconds
        self._last_good=None
        self._last_drop=None
        self._active={}
        self._next=0

    def _reserved(self):
        remaining=Bytes()
        for record in self._active.values():
            remaining+=record.lease.forecast.remaining(record.charged)
        return remaining

    def _status(self):
        reserved=self._reserved()
        try:
            fresh=self._probe()
            if not isinstance(fresh,Sample):
                raise ValueError("Probe did not return both volumes")
            previous=self._last_good
            if previous is not None:
                if fresh.at<previous.at or (fresh.at==previous.at and fresh!=previous):
                    raise ValueError("Stale or inconsistent volume sample")
                if fresh.c_free<previous.c_free:
                    self._last_drop=fresh.at
                elif fresh.c_free>previous.c_free:
                    self._last_drop=None
            self._last_good=fresh
            falling=self._last_drop is not None and fresh.at-self._last_drop<=self._window
            c=Pressure.NORMAL if fresh.c_free>=C_WARN else (Pressure.CRITICAL if falling else Pressure.WARNING)
            d=Pressure.CRITICAL if fresh.d_free<D_KEEP else (
                Pressure.WARNING if fresh.d_free<D_WARN else Pressure.NORMAL)
            return Status(fresh,c,d,falling,reserved)
        except (OSError,ValueError,TypeError,OverflowError,AttributeError):
            # No stale-good admission. Leave last valid trend for later continuity.
            return Status(None,Pressure.UNKNOWN,Pressure.UNKNOWN,None,reserved)

    def status(self):
        with self._hold:
            return self._status()

    def try_reserve(self,job,lane,forecast):
        """A successful returned lease is the only authority to start a worker."""
        if type(job) is not str or not job or len(job)>128 or not isinstance(lane,Lane) or not isinstance(forecast,Bytes):
            raise ValueError("Invalid reservation identity or budget")
        with self._hold:
            state=self._status()
            sample=state.sample
            if sample is None:
                return Decision(Admission.REJECT,"volume_sample_unavailable",state)
            p_c=sample.c_free-state.reserved.c-forecast.c
            p_d=sample.d_free-state.reserved.d-forecast.d
            def no(code,reason):
                return Decision(code,reason,state,p_c,p_d)
            if Pressure.CRITICAL in (state.c,state.d):
                return no(Admission.REJECT,"volume_critical")
            if p_d<D_KEEP:
                return no(Admission.REJECT,"projected_d_below_reserve")
            # At a flat-low C warning, allow zero-C work only if it would not add
            # to currently promised C writes. At NORMAL, protect the requested C target.
            if state.reserved.c+forecast.c and p_c<C_WARN:
                return no(Admission.WARNING,"projected_c_below_target")
            if job in self._active or any(x.lease.lane==lane for x in self._active.values()):
                return no(Admission.WARNING,"existing_job_or_lane_busy")
            if lane is Lane.VIDEO and Pressure.WARNING in (state.c,state.d):
                return no(Admission.WARNING,"video_deferred_at_warning")
            self._next+=1
            lease=Lease(job,lane,self._next,forecast)
            self._active[job]=_Active(lease)
            return Decision(Admission.ACCEPT,"reserved",state,p_c,p_d,lease)

    def _get(self,lease):
        if not isinstance(lease,Lease):
            raise ValueError("Invalid lease")
        active=self._active.get(lease.job)
        if active is None or active.lease is not lease:
            raise ValueError("Stale or foreign lease")
        return active

    def note_owned_allocation(self,lease,attributed):
        """Report verified task-owned *current physical bytes*, observed before the probe.

        Invoke only after flush and real allocated-size observation, while that private
        data remains present. Logical lengths, inferred system deltas, deflated archives,
        and a mere write request are NOT credit. Passing None revokes credits if they
        can no longer be attributed. If no such observer exists do not issue credits.
        """
        if attributed is not None and not isinstance(attributed,Bytes):
            raise ValueError("Allocation must be independently attributed to this lease")
        with self._hold:
            active=self._get(lease)
            active.charged=attributed or Bytes()
            if active.charged.c>lease.forecast.c or active.charged.d>lease.forecast.d:
                # Latch the breach, never erase it when observed data later shrinks.
                active.exceeded=True
            return self._health_locked(active)

    def running_health(self,lease):
        with self._hold:
            return self._health_locked(self._get(lease))

    def _health_locked(self,active):
        pressure=self._status()
        if active.exceeded:
            code="OWN_BUDGET_EXCEEDED_NO_PUBLICATION"
        elif pressure.c is not Pressure.NORMAL or pressure.d is not Pressure.NORMAL:
            code="PROTECT_IN_FLIGHT_RECHECK_BEFORE_MORE_WRITES"
        else:
            code="UNCHANGED_WITHIN_RESERVATION"
        return JobHealth(pressure,not active.exceeded,not active.exceeded,code,
                         active.lease.forecast.remaining(active.charged))

    def release(self,lease):
        """Release only after the caller verifies no child/write owner remains."""
        with self._hold:
            self._get(lease)
            del self._active[lease.job]
