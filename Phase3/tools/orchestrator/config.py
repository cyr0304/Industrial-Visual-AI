"""本机路径、阶段和生产配置。"""

import hashlib
import json
import os
import shutil
from datetime import datetime, timezone, timedelta
from pathlib import Path

HOME = Path(__file__).resolve().parent
PHASE = HOME.parents[1]
WORKSPACE = PHASE.parent
OUTPUT = PHASE / "outputs/phase3-3"
UPSTREAM = PHASE / "outputs/phase3-1-r1/tools/cad-pipeline"
PARSER = PHASE / "cad-parser"
VIEWER = HOME / "viewer"
BLENDER = Path(os.environ.get("PHASE33_BLENDER", r"D:\Program Files\Blender Foundation\blender-5.2.3-windows-x64\blender.exe"))
NODE = shutil.which("node")
MAX_INPUT = 16 * 1024**2
MAX_STAGE = 512 * 1024**2
MAX_JOBS = 300
MAX_STORE = 12 * 1024**3
SETTINGS = {"version": "3.3.0", "linear_mm": 0.12, "angular_rad": 0.25}
STAGES = {
    "receive": "文件接收", "audit": "CAD 审计", "geometry": "几何转换", "blender": "Blender 生成",
    "export": "GLB 导出", "qa": "GLB 验收", "viewer": "Viewer 生成", "browser": "浏览器测试", "delivery": "交付打包",
}
STATUS = {
    "QUEUED": "等待中", "RUNNING": "正在执行", "PASSED": "已通过", "FAILED": "失败",
    "BLOCKED": "阻塞", "CANCELLED": "已取消", "COMPLETED": "已完成",
}


def now():
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="milliseconds")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def signature(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save(path, value):
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    tmp.replace(path)


def inventory(root):
    return {p.relative_to(root).as_posix(): digest(p) for p in sorted(root.rglob("*")) if p.is_file()}


class Blocked(RuntimeError):
    pass


class Cancelled(RuntimeError):
    pass


def launch_env(temp):
    keys = ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "PROGRAMFILES", "PROGRAMFILES(X86)")
    env = {key: os.environ[key] for key in keys if key in os.environ}
    env.update(TEMP=str(temp), TMP=str(temp), PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1",
               NO_PROXY="*", BLENDER_USER_CONFIG=str(temp / "blender-config"),
               BLENDER_USER_SCRIPTS=str(temp / "blender-scripts"),
               BLENDER_USER_DATAFILES=str(temp / "blender-data"))
    return env
