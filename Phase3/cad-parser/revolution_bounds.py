"""Tight support certificates for one analytically defined class of OCCT faces.

An unconstrained spin gives an upper support on a rectangular UV enclosure.
Only use it if the supporting point is attained in the interior of the
trimmed face. The input conservative bounds remain authoritative otherwise.
No mesh points or tessellation state are used.
"""
from dataclasses import dataclass
from math import atan2, ceil, cos, floor, fsum, hypot, isfinite, sin, sqrt, tau

from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepClass import BRepClass_FaceClassifier
from OCP.BRepTools import BRepTools
from OCP.Bnd import Bnd_Box
from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_SurfaceOfRevolution
from OCP.TopAbs import TopAbs_FACE, TopAbs_IN, TopAbs_SHELL, TopAbs_SOLID
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS, TopoDS_Iterator
from OCP.gp import gp_Pnt2d

# Numerical envelope/attainment tolerance in world mm, not a QA tolerance.
# Only a certified, conservative upper bound + padding is returned.
_ABS_ROUNDOFF_MM = 1e-7
_MAX_PROOF_GAP_MM = 1e-6
_CLASSIFIER_TOL = 1e-9


@dataclass(frozen=True)
class FaceExtreme:
    axis: int
    sign: int
    upper_support: float
    point: tuple
    uv: tuple


def _dot(a, b):
    return fsum(x * y for x, y in zip(a, b, strict=True))


def _minus(a, b):
    return tuple(x - y for x, y in zip(a, b, strict=True))


def _times(a, factor):
    return tuple(x * factor for x in a)


def _many_turns_in_interval(angle, lo, hi):
    low_index = ceil((lo - angle) / tau)
    high_index = floor((hi - angle) / tau)
    return tuple(angle + n * tau for n in range(low_index, high_index + 1))


def _interior_point_is_accepted(face, u, v, bounds):
    u0, u1, v0, v1 = bounds
    return (u0 + 1e-8 < u < u1 - 1e-8 and v0 + 1e-8 < v < v1 - 1e-8 and
            BRepClass_FaceClassifier(face, gp_Pnt2d(u, v), _CLASSIFIER_TOL).State() == TopAbs_IN)


def certify_face_extreme(face, axis, sign):
    """Return an outward support bracket iff a real interior point attains it.

    The extremized coordinate is sign * point[axis]; sign=-1 gives the lower
    boundary. Unsupported, ambiguous, unbounded, or unattained cases decline.
    """
    if axis not in (0, 1, 2) or sign not in (-1, 1):
        raise ValueError("invalid support direction")
    try:
        adaptor = BRepAdaptor_Surface(face)
        if adaptor.GetType() != GeomAbs_SurfaceOfRevolution:
            return None
        uv = BRepTools.UVBounds_s(face)
        u0, u1, v0, v1 = uv
        if (not all(isfinite(x) and abs(x) < 100*tau for x in uv)
                or not 0 < u1-u0 <= tau+1e-8 or not 0 < v1-v0 <= tau+1e-8):
            return None
        meridian = adaptor.BasisCurve()
        if meridian.GetType() != GeomAbs_Circle:
            return None
        circle = meridian.Circle()
        center = circle.Location().Coord()
        radius = circle.Radius()
        basis = circle.Position()
        axis_of_revolution = adaptor.AxeOfRevolution()
        origin = axis_of_revolution.Location().Coord()
        direction = axis_of_revolution.Direction().Coord()
        scale = max(1, radius, hypot(*center), hypot(*origin))
        if not isfinite(scale) or not 0 < radius <= 1e5 or scale > 1e5:
            return None
        padding = _ABS_ROUNDOFF_MM + scale * 2e-13

        # The circle's Cartesian meridian in world space is exactly:
        # center + radius*cos(v)*basis.X + radius*sin(v)*basis.Y.
        profile = (_minus(center, origin),
                   _times(basis.XDirection().Coord(), radius),
                   _times(basis.YDirection().Coord(), radius))
        h = tuple(_dot(p, direction) for p in profile)
        projected = tuple(_minus(p, _times(direction, z)) for p, z in zip(profile, h))
        base = max(projected, key=lambda p: hypot(*p))
        if hypot(*base) <= padding:
            return None
        r_dir = _times(base, 1/hypot(*base))
        r = tuple(_dot(p, r_dir) for p in projected)
        # Expand the triangle inequality if directions differ from coplanarity
        # by floating error; decline materially non-coplanar cases.
        radial_residual = fsum(hypot(*_minus(p, _times(r_dir, x))) for p, x in zip(projected, r))
        if radial_residual > padding:
            return None

        # Refuse to combine OCCT coordinate representations if the adaptor's
        # located U=0 profile and the directly returned meridian disagree.
        for v in (v0, (v0+v1)/2, v1):
            at_u_zero = adaptor.Value(0, v).Coord()
            at_meridian = meridian.Value(v).Coord()
            if hypot(*_minus(at_u_zero, at_meridian)) > padding:
                return None

        # Spin over all U: fixed V has axis displacement h(V) plus
        # transverse support sqrt(1-D_axis²) * |r(V)|. The unrestricted
        # spin cannot underbound the actual trimmed face.
        axial = sign * direction[axis]
        transverse = sqrt(max(0, (1-direction[axis])*(1+direction[axis])))
        extrema = []
        for spin_sign in (-1, 1):
            a, b, c = (axial*t + spin_sign*transverse*q for t, q in zip(h, r))
            v_peak = atan2(c,b)
            v_options = (v0, v1, *_many_turns_in_interval(v_peak, v0, v1))
            extrema.extend((fsum((sign*origin[axis], a, b*cos(v), c*sin(v))), v) for v in v_options)
        max_analytic = max(extrema)[0]
        upper = max_analytic + transverse*radial_residual + padding

        # Locate a supporting U by its actual directional sinusoid. No
        # extrapolated UV point is accepted without membership in the face.
        for estimate, v in sorted(set(extrema), reverse=True):
            if max_analytic-estimate > padding:
                break
            q0,q1,q2 = (sign*adaptor.Value(u, v).Coord()[axis] for u in (0, tau/4, tau/2))
            mid = (q0+q2)/2
            if hypot(q0-mid, q1-mid) <= padding:
                candidates = ((u0+u1)/2,)
            else:
                spin_peak = atan2(q1-mid, q0-mid)
                candidates = _many_turns_in_interval(spin_peak, u0, u1)
            for u in candidates:
                if not _interior_point_is_accepted(face, u, v, uv):
                    continue
                point = adaptor.Value(u, v).Coord()
                gap = upper-sign*point[axis]
                if all(map(isfinite, point)) and 0 <= gap <= _MAX_PROOF_GAP_MM:
                    return FaceExtreme(axis, sign, upper, point, (u,v))
    except (ArithmeticError, RuntimeError, TypeError, ValueError):
        # An absent proof is not a reason to replace the conservative bound.
        return None
    return None


def tighten_closed_solid_bounds(shape, low, high):
    """Narrow a finite box for a closed solid only on independently certified sides."""
    original = (tuple(low), tuple(high))
    if not (len(low) == len(high) == 3 and
            all(isfinite(v) and abs(v) <= 1e5 for v in (*low, *high)) and
            all(lo < hi for lo, hi in zip(low, high, strict=True))):
        return original
    try:
        if shape.IsNull() or shape.ShapeType() != TopAbs_SOLID:
            return original
        children = TopoDS_Iterator(shape)
        if not children.More():
            return original
        while children.More():
            shell = children.Value()
            if shell.ShapeType() != TopAbs_SHELL or not BRep_Tool.IsClosed_s(shell):
                return original
            children.Next()

        e = TopExp_Explorer(shape, TopAbs_FACE)
        faces, rev = [], set()
        while e.More():
            f = TopoDS.Face(e.Current())
            if BRepAdaptor_Surface(f).GetType() == GeomAbs_SurfaceOfRevolution:
                rev.add(len(faces))
            faces.append(f)
            e.Next()
        if not rev:
            return original
        boxes = []
        for f in faces:
            box = Bnd_Box()
            BRepBndLib.AddOptimal_s(f, box, False, False)
            if box.IsVoid() or box.IsOpen() or box.IsWhole():
                return original
            boxes.append((box.CornerMin().Coord(), box.CornerMax().Coord()))
        if not all(isfinite(v) and abs(v) <= 1e5 for lo, hi in boxes for v in (*lo, *hi)):
            return original

        adjusted = [list(low),list(high)]
        for slot, sign in enumerate((-1,1)):
            limit = original[slot]
            for axis in range(3):
                supports = [sign*box[slot][axis] for box in boxes]
                peak = max(supports)
                if abs(peak-sign*limit[axis]) > _MAX_PROOF_GAP_MM:
                    continue
                # Every face that originally attained the conservative max
                # must have a new valid certificate, or it retains its old bound.
                for i in rev:
                    if peak-supports[i] <= _MAX_PROOF_GAP_MM:
                        certificate = certify_face_extreme(faces[i], axis, sign)
                        if certificate is not None and certificate.upper_support < supports[i]:
                            supports[i] = certificate.upper_support
                new = sign * max(supports)
                if sign*new < sign*original[slot][axis]:
                    adjusted[slot][axis] = new
        if any(lo >= hi for lo, hi in zip(*adjusted, strict=True)):
            return original
        return tuple(adjusted[0]), tuple(adjusted[1])
    except (ArithmeticError, RuntimeError, TypeError, ValueError):
        return original
