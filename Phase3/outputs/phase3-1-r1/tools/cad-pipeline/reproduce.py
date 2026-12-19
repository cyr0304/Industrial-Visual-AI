"""从登记的 STEP 复现交付件，并校验正式目录。"""

import argparse
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from common import DELIVERY, WORK, digest, require, work_directory, write_json
from verify_checksums import verify


def run(script, *args):
    result = subprocess.run([sys.executable, "-B", str(script), *(str(arg) for arg in args)], check=False)
    require(result.returncode == 0, f"{script.name} 执行失败，退出码 {result.returncode}。请查看终端输出及本轮报告。")


def compare(folder, pattern, out, expected_count):
    sources = sorted((DELIVERY / folder).glob(pattern))
    require(len(sources) == expected_count, f"正式交付的 {folder} 文件数量不符。")
    results = []
    for original in sources:
        relative = original.relative_to(DELIVERY)
        rebuilt = out / relative
        expected = digest(original)
        require(rebuilt.is_file() and digest(rebuilt) == expected, f"复现文件哈希不同或文件缺失 {relative}。")
        results.append({"path": relative.as_posix(), "sha256": expected})
    return results


def main():
    parser = argparse.ArgumentParser(description="复现三份登记样本的 GLB 和中文预览，验证正式交付目录完整性。")
    parser.add_argument("--out", type=Path, help="复现工作目录，默认在 Phase 3-1 工作区创建带时间戳的子目录。")
    parser.add_argument("--blender", type=Path, help="Blender 可执行文件。")
    args = parser.parse_args()
    out = work_directory(args.out or WORK / datetime.now().strftime("本地复现-%Y%m%d-%H%M%S-%f"))
    manifest = DELIVERY / "manifests/Phase3-1-SHA256SUMS.txt"
    manifest_hash = digest(manifest)
    before = verify(DELIVERY, manifest)
    print(f"复现前，正式交付 {before} 项 SHA-256 通过。", flush=True)
    out.mkdir(parents=True, exist_ok=False)
    print(f"本轮复现目录 {out}", flush=True)
    tool = Path(__file__).resolve().parent
    blender = ["--blender", args.blender] if args.blender else []
    try:
        run(tool / "convert.py", "--out", out, "--linear-mm", 0.12, "--angular-rad", 0.25, *blender)
        run(tool / "validate.py", "--out", out)
        run(DELIVERY / "tests/inspect_source_overlap.py", "--out", out)
        run(tool / "previews.py", "--out", out)
        glb = compare("glb", "*.glb", out, 3)
        previews = compare("previews", "*.png", out, 7)
    finally:
        after = verify(DELIVERY, manifest)
        require(after == before and digest(manifest) == manifest_hash, "正式交付的校验清单在复现期间发生变化。")
        print(f"复现后，正式交付 {after} 项 SHA-256 通过。", flush=True)
    write_json(out / "reports/交付复现.json", {"status": "PASS", "delivery": str(DELIVERY), "run": str(out),
               "manifest_sha256": manifest_hash, "checks_before": before, "checks_after": after,
               "glb": glb, "previews": previews})
    print("三份 GLB 和七张预览与正式交付逐文件哈希一致。", flush=True)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        print(f"复现失败。{error}", file=sys.stderr)
        raise SystemExit(1) from None
