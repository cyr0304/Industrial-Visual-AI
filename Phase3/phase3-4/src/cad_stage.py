"""在独立任务目录运行冻结 CAD 转换链。"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PHASE = ROOT.parent
R1 = PHASE / "tools/orchestrator"
sys.path.insert(0, str(R1))
from config import Blocked, UPSTREAM, save
from inputs import check, record_for
sys.path.insert(0, str(UPSTREAM))
from common import Blocked as GeometryBlocked


def receive(source, folder):
    data = source.read_bytes()
    meta = check(source.name, data)
    physical = re.sub(rb"/\*.*?\*/|'(?:[^']|'')*'", b" ", data, flags=re.S)
    if not re.search(rb"\bLENGTH_UNIT\s*\(", physical, re.I):
        raise Blocked("STEP 未显式声明源长度单位。")
    ids = re.findall(rb"#\s*(\d+)\s*=", physical)
    if len(ids) != len(set(ids)):
        raise Blocked("STEP 实体编号重复，无法建立唯一源映射。")
    folder.mkdir()
    (folder / "input.step").write_bytes(data)
    save(folder / "source.json", record_for(meta))


def worker(name, stages):
    def local_only(event, _args):
        if event.startswith("socket.") or event in {"subprocess.Popen", "os.system", "os.startfile", "os.exec", "os.spawn"}:
            raise PermissionError("CAD 计算阶段禁止网络和外部进程。")

    sys.addaudithook(local_only)
    from cad_worker import audit, geometry, qa
    {"audit": audit, "geometry": geometry, "qa": qa}[name](
        stages, Path.cwd(), {"linear_mm": 0.12, "angular_rad": 0.25})


if __name__ == "__main__":
    sys.stderr.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        if sys.argv[1] == "receive":
            receive(Path(sys.argv[2]), Path(sys.argv[3]))
        else:
            worker(sys.argv[1], Path(sys.argv[2]))
    except (Blocked, GeometryBlocked) as error:
        print(error, file=sys.stderr)
        sys.exit(23)
