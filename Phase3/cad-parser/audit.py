"""运行 Phase 3-0 本地审计。"""

import argparse
import json
import os
import sys
from pathlib import Path

from input_manager import register_input
from occt_reader import inspect
from preview import render


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def main():
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description="本地 STEP 文件登记、B-rep 审计与几何预览。", add_help=False)
    parser._positionals.title = "位置参数"
    parser._optionals.title = "选项"
    parser.add_argument("-h", "--help", action="help", help="显示此帮助并退出。")
    parser.add_argument("--input", type=Path, nargs="+", metavar="路径", help="一份或多份 STEP；省略时读取输入目录直属文件。")
    parser.add_argument("--input-dir", type=Path, default=root / "CAD-Inputs", metavar="目录", help="输入、来源记录及只读副本的根目录。")
    parser.add_argument("--output-dir", type=Path, default=root / "outputs", metavar="目录", help="审计 JSON 和预览的输出目录。")
    default_font = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts/msyh.ttc"
    parser.add_argument("--font", type=Path, default=default_font, metavar="字体文件", help="用于预览文字的简体中文字体。")
    args = parser.parse_args()
    input_dir = args.input_dir.resolve()
    output_dir = args.output_dir.resolve()
    originals = input_dir / "originals"
    provenance_path = input_dir / "provenance" / "source-register.json"
    provenance = json.loads(provenance_path.read_text(encoding="utf-8-sig")) if provenance_path.is_file() else {}
    sources = args.input
    if not sources:
        sources = sorted(p for p in input_dir.glob("*") if p.is_file() and p.suffix.lower() in {".step", ".stp"})
    if not sources:
        print("未找到待审计的 STEP 文件。", file=sys.stderr)
        return 2

    registry = []
    files = []
    for source in sources:
        print(f"审计 {source.name}", flush=True)
        record = None
        try:
            record = register_input(source, originals, provenance.get(source.name, {}))
            registry.append(record)
            if record["external_reference_signals"]:
                record["geometry_import_status"] = "BLOCKED"
                record["assembly_structure_status"] = "NOT_TESTED"
                files.append({
                    "input_id": record["input_id"], "geometry_status": "BLOCKED",
                    "message": "检测到外部引用线索，需先核对关联文件。",
                })
                continue
            result, _, preview_shapes = inspect(Path(record["working_copy"]), record["external_reference_signals"])
            record["geometry_import_status"] = result["geometry_status"]
            record["assembly_structure_status"] = result["assembly_status"]
            result.update({"input_id": record["input_id"], "file_name": record["file_name"], "sha256": record["sha256"]})
            result["preview"] = {"status": "SKIPPED"}
            if result["geometry_status"] == "PASS" and result["source_unit_status"] == "PASS":
                preview_path = output_dir / "previews" / f"{record['input_id']}.png"
                preview_path.parent.mkdir(parents=True, exist_ok=True)
                try:
                    preview_title = record["provenance"].get("preview_title", "本地 STEP 输入")
                    result["preview"] = render(preview_path, preview_title, preview_shapes, result["root_geometry"], args.font)
                    result["preview"]["relative_path"] = preview_path.relative_to(output_dir).as_posix()
                except Exception as error:
                    result["preview"] = {"status": "FAIL", "error": str(error)}
            files.append(result)
        except Exception as error:
            if record:
                record["geometry_import_status"] = "FAIL"
                record["assembly_structure_status"] = "NOT_TESTED"
            files.append({"file_name": source.name, "geometry_status": "FAIL", "error": str(error)})

    passing = [row["input_id"] for row in files if row["geometry_status"] == row.get("source_unit_status") == "PASS"]
    audit = {"phase": "3-0", "gate": "PASS" if passing else "BLOCKED", "geometry_gate_inputs": passing, "files": files}
    write_json(input_dir / "CAD-Input-Registry.json", {"schema_version": 1, "files": registry})
    write_json(output_dir / "reports" / "Phase3-0-CAD-Audit.json", audit)
    for result in files:
        print(f"{result.get('file_name', result.get('input_id'))} | 几何 {result['geometry_status']} | 预览 {result.get('preview', {}).get('status', 'NOT_TESTED')}")
        if "error" in result:
            print(f"  错误 {result['error']}", file=sys.stderr)
    return 0 if passing and all(
        row["geometry_status"] == "PASS" and row["preview"]["status"] == "PASS" for row in files
    ) else 1


if __name__ == "__main__":
    raise SystemExit(main())
