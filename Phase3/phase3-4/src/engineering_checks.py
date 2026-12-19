"""工程候选配置预检。运行器另设书面签认门禁。"""

import math


def motion_input(candidate, reference, tolerance_deg):
    if candidate is None:
        raise ValueError("缺少运动配置。")
    if candidate["revision"] != reference["revision"] or candidate["input_sha256"] != reference["input_sha256"]:
        raise ValueError("运动配置与产品版本或 STEP 哈希不符。")
    if candidate["axis"] != reference["axis"] or candidate["pivot_mm"] != reference["pivot_mm"]:
        raise ValueError("运动轴或枢轴与参考不符。")
    if candidate["moving"] != reference["moving"]:
        raise ValueError("运动实例集合与参考不符。")
    if candidate["direction"] != reference["direction"]:
        raise ValueError("运动方向与参考不符。")
    if not math.isclose(candidate["drive_ratio"], reference["drive_ratio"], abs_tol=1e-9, rel_tol=0):
        raise ValueError("运动传动比与参考不符。")
    poses = candidate["reference_pose_angles_deg"]
    low, high = reference["travel_deg"]
    if any(not math.isfinite(v) or v < low - tolerance_deg or v > high + tolerance_deg for v in poses):
        raise ValueError("运动参考姿态超出行程。")
    if candidate["travel_deg"] != reference["travel_deg"] or len(poses) != len(reference["reference_pose_angles_deg"]):
        raise ValueError("行程或参考姿态数量与预期不符。")
    if any(abs(a - b) > tolerance_deg for a, b in zip(poses, reference["reference_pose_angles_deg"], strict=True)):
        raise ValueError("运动参考姿态与预期不符。")


def fixed_section_input(vertices, plane_point, plane_normal, closed, tolerance_mm):
    if not closed:
        raise ValueError("开口体不支持可靠封口。")
    norm = math.hypot(*plane_normal)
    if norm == 0 or not math.isfinite(norm):
        raise ValueError("剖面法向无效。")
    if not vertices:
        raise ValueError("缺少几何用于检查剖面。")
    distances = [sum((coordinate - origin) * direction / norm
                     for coordinate, origin, direction in zip(vertex, plane_point, plane_normal, strict=True))
                 for vertex in vertices]
    low, high = min(distances), max(distances)
    if abs(low) <= tolerance_mm or abs(high) <= tolerance_mm:
        raise ValueError("切线或近共面剖切，无法保证封口。")
    if low > 0 or high < 0:
        raise ValueError("剖面未穿过实体两侧。")
    return {"min_signed_distance_mm": low, "max_signed_distance_mm": high}
