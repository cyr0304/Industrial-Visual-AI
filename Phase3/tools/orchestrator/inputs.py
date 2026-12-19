"""仅接收独立的 STEP Part 21 文件，并核对实际字节。"""

import hashlib
import sys
from pathlib import Path

from config import MAX_INPUT, PARSER, PHASE, load, Blocked

sys.path.insert(0, str(PARSER))
from input_manager import inspect_file

REGISTRY = PHASE / "CAD-Inputs/CAD-Input-Registry.json"


def check(name, data):
    if not 0 < len(data) <= MAX_INPUT:
        raise ValueError("单个 STEP 文件须在 16 MiB 以内且包含数据。")
    if len(name) > 180 or not name or name != Path(name).name or any(ord(c) < 32 or c in ':*?"<>|/\\' for c in name):
        raise ValueError("文件名无效。")
    info = inspect_file(Path(name), data)
    if info["external_reference_signals"]:
        raise Blocked("检测到外部引用，当前仅接受自包含的 STEP 文件。")
    return {"name": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest(), "inspection": info}


def record_for(meta):
    known = next((row for row in load(REGISTRY)["files"] if row["sha256"] == meta["sha256"]), None)
    record = {key: known[key] for key in ("input_id", "license_status", "provenance")} if known else {
        "input_id": "cad-" + meta["sha256"][:16], "license_status": "UNKNOWN",
        "provenance": {"preview_title": "本地 CAD 模型 " + meta["sha256"][:8].upper()},
    }
    return {**record, "file_name": meta["name"], "sha256": meta["sha256"], "size_bytes": meta["size"],
            "reference_baseline": bool(known)}
