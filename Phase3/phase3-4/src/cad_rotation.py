"""将 Blender 导出的浮点旋转四元数归一化，仅用于新建夹具。"""

import json
import math
import struct


def normalize_glb_rotation(path, expected=None, matrix=None):
    data = path.read_bytes()
    magic, version, total, json_size, chunk_type = struct.unpack_from("<4sIII4s", data)
    if (magic, version, total, chunk_type) != (b"glTF", 2, len(data), b"JSON"):
        raise ValueError("GLB 头与自建夹具的导出契约不符。")
    doc = json.loads(data[20:20 + json_size])
    changed = []
    for node in doc["nodes"]:
        rotation = node.get("rotation")
        if rotation is None:
            continue
        norm = math.hypot(*rotation)
        if not math.isfinite(norm) or abs(norm - 1) > 1e-6:
            raise ValueError("导出四元数偏离单位范数。")
        if norm != 1:
            normalized = [value / norm for value in rotation]
            if expected is not None:
                reference = expected[node["extras"]["cad_node_id"]]
                current = matrix(node)
                candidate = matrix({**node, "rotation": normalized})
                errors = [max(abs(a-b) for left, right in zip(item, reference)
                              for a, b in zip(left, right)) for item in (current, candidate)]
                if errors[0] <= errors[1]:
                    continue
            node["rotation"] = normalized
            changed.append({"id": node["extras"]["cad_node_id"], "original_norm": norm})
    if changed:
        raw = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        raw += b" " * (-len(raw) % 4)
        tail = data[20 + json_size:]
        temporary = path.with_suffix(".tmp")
        temporary.write_bytes(struct.pack("<4sIII4s", b"glTF", 2, 20 + len(raw) + len(tail),
                                          len(raw), b"JSON") + raw + tail)
        temporary.replace(path)
    return changed
