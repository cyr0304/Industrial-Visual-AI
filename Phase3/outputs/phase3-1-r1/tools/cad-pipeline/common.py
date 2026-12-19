"""管线共用的数据和坐标约定。"""

import hashlib
import json
import math
from pathlib import Path

PHASE = Path(__file__).resolve().parents[4]
DELIVERY = Path(__file__).resolve().parents[2]
WORK = PHASE / "outputs/phase3-1-work"
IDENTITY = ((1, 0, 0, 0), (0, 1, 0, 0), (0, 0, 1, 0), (0, 0, 0, 1))
SOURCE_TO_GLTF = ((1, 0, 0, 0), (0, 0, 1, 0), (0, -1, 0, 0), (0, 0, 0, 1))
GLTF_TO_SOURCE = tuple(zip(*SOURCE_TO_GLTF))


class Blocked(ValueError):
    """缺少可信输入、工具或受支持的解析条件。"""


def require(condition, message):
    if not condition:
        raise ValueError(message)


def work_directory(path):
    out = path.resolve()
    require(out != WORK and out.is_relative_to(WORK), f"复现输出必须是 {WORK} 下的独立子目录。")
    return out


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    with temp.open("w", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
    temp.replace(path)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def stable_digest(value):
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def multiply(left, right):
    return tuple(tuple(sum(a * b for a, b in zip(row, col)) for col in zip(*right)) for row in left)


def transform(matrix, point):
    return tuple(sum(a * b for a, b in zip(row, (*point, 1))) for row in matrix[:3])


def translation_scale(matrix, factor):
    return [list(row[:3]) + [row[3] * factor] for row in matrix[:3]] + [list(matrix[3])]


def sub(a, b):
    return tuple(x - y for x, y in zip(a, b))


def dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def cross(a, b):
    return a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]


def bounds(points):
    axes = list(zip(*points))
    require(len(axes) == 3, "没有有效的三维坐标可计算包围盒。")
    low = [min(axis) for axis in axes]
    high = [max(axis) for axis in axes]
    return {"min": low, "max": high, "size": list(sub(high, low))}


def box_union(boxes):
    return bounds(box[field] for box in boxes for field in ("min", "max"))


def bbox_comparison(actual, expected):
    tolerance = [max(0.5, length * 0.005) for length in expected["size"]]
    errors = {field: [abs(v) for v in sub(actual[field], expected[field])] for field in ("min", "max", "size")}
    return {"status": "PASS" if all(e <= t for values in errors.values() for e, t in zip(values, tolerance)) else "FAIL",
            "actual_mm": actual, "reference_mm": expected, "absolute_error_mm": errors, "tolerance_mm": tolerance}


def close_values(a, b, absolute=1e-6):
    return all(math.isclose(x, y, abs_tol=absolute, rel_tol=0) for x, y in zip(a, b, strict=True))
