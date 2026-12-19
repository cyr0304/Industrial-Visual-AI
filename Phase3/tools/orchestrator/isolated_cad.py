"""隔离 Python 环境，并拒绝 CAD 阶段通过 Python 建立网络或外部进程。"""

import runpy
import sys
from pathlib import Path


def local_only(event, args):
    if event.startswith("socket.") or event in {"subprocess.Popen", "os.system", "os.startfile", "os.exec", "os.spawn"}:
        raise PermissionError("CAD 阶段禁止网络及外部进程。")


if __name__ == "__main__":
    directory = Path(__file__).resolve().parent
    sys.path.insert(0, str(directory))
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')
    sys.addaudithook(local_only)
    runpy.run_path(str(directory / "cad_worker.py"), run_name="__main__")
