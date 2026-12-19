"""OCCT boxes may contain finite doubles that represent kernel infinity."""
import hashlib
import math
import re

from OCP.Precision import Precision
from OCP.STEPConstruct import STEPConstruct
from OCP.StepShape import StepShape_OpenShell


class InvalidBounds(ValueError):
    pass


def checked_box(box):
    if box.IsVoid() or box.IsWhole() or box.IsOpen():
        raise InvalidBounds("void/open/whole OCCT box")
    low = list(box.CornerMin().Coord())
    high = list(box.CornerMax().Coord())
    size = [b - a for a, b in zip(low, high)]
    if any(not math.isfinite(n) or Precision.IsInfinite_s(n) for n in (*low, *high, *size)):
        raise InvalidBounds("non-finite value or OCCT infinite-distance sentinel")
    if any(n < 0 for n in size):
        raise InvalidBounds("inverted extent")
    return {"min": low, "max": high, "size": size}


class SourceIssueHints:
    """Optional evidence only; never infer geometry or unblock an invalid file."""
    def __init__(self, path, source_digest, model, step):
        self.path, self.source_digest = path, source_digest
        self.model, self.step = model, step
        self.records = self.shells = None

    def physical(self, index, expected):
        if not index:
            return None
        if self.records is None:
            try:
                source = self.path.read_bytes()
            except OSError:
                self.records = []
                return None
            if hashlib.sha256(source).digest() != self.source_digest:
                self.records = []
                return None
            # Match DATA entity declarations, skipping string and comment payloads.
            pattern = rb"/\*.*?\*/|'(?:[^']|'')*'|#\s*(\d+)\s*=\s*([A-Z][A-Z_0-9]*|\()"
            rows = [(int(m[1]), m[2].decode("ascii").upper())
                    for m in re.finditer(pattern, source, re.S | re.I) if m[1]]
            self.records = rows if len(rows) == self.model.NbEntities() and len({n for n,_ in rows}) == len(rows) else []
        if not 1 <= index <= len(self.records):
            return None
        number, token = self.records[index-1]
        if token != expected or self.model.IdentLabel(self.model.Value(index)) not in (0, number):
            return None
        return f"#{number}"

    def source_shells(self, free_shells):
        if self.shells is None:
            process = self.step.WS().TransferReader().TransientProcess()
            self.shells = []
            for index in range(1, self.model.NbEntities()+1):
                entity = self.model.Value(index)
                if isinstance(entity, StepShape_OpenShell):
                    shape = STEPConstruct.FindShape_s(process, entity)
                    number = self.physical(index, "OPEN_SHELL")
                    if number and not shape.IsNull():
                        self.shells.append((number, shape))
        return [number for number, source in self.shells if any(s.IsPartner(source) for s in free_shells)]
