"""只读核验 Phase 3-0 输入保护、BV-02 冻结交付和 RC3 签收包。"""

import argparse
import hashlib
import zipfile
from pathlib import Path

from common import DELIVERY, PHASE, digest, read_json, require, write_json

WORKSPACE = PHASE.parent
FREEZE = WORKSPACE / "BV-02/release/BV-02-Final-Freeze"
RC3 = WORKSPACE / "BV-02/phase2/phase2-5-web/phase2-5.5/release/BV02-Phase2-5-Final-Freeze"


def compare_list(path, root, separator):
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        expected, relative = line.split(separator, 1)
        file = (root / relative).resolve()
        require(file.is_relative_to(WORKSPACE) and file.is_file(), f"保护清单路径无效 {relative}。")
        actual = digest(file)
        rows.append({"path": file.relative_to(WORKSPACE).as_posix(), "expected_sha256": expected,
                     "actual_sha256": actual, "status": "PASS" if expected == actual else "FAIL"})
    return rows


def inspect_inputs(registry):
    inputs = []
    for row in read_json(registry)["files"]:
        copies = []
        for role in ("original_path", "working_copy"):
            path = (registry.parent / row[role]).resolve()
            try:
                actual = digest(path)
                info = path.stat()
                readonly = not bool(info.st_mode & 0o222)
                reasons = []
                if actual != row["sha256"] or info.st_size != row["size_bytes"]:
                    reasons.append("文件哈希或字节数与登记不符。")
                if not readonly:
                    reasons.append("文件缺少只读保护。")
                copies.append({"role": role, "path": str(path), "sha256": actual, "size_bytes": info.st_size,
                               "windows_readonly_attribute": readonly, "status": "FAIL" if reasons else "PASS",
                               "failure_reasons": reasons})
            except OSError:
                copies.append({"role": role, "path": str(path), "status": "FAIL", "failure_reasons": ["无法读取登记的 STEP 文件。"]})
        inputs.append({"input_id": row["input_id"], "copies": copies})
    return inputs


def main():
    parser = argparse.ArgumentParser(description="只读复核原件、Phase 3-0 与 BV-02 冻结保护。")
    parser.add_argument("--out", type=Path, default=DELIVERY)
    args = parser.parse_args()
    out = args.out.resolve()
    require(out.is_relative_to(DELIVERY.resolve()), "保护校验报告路径超出 Phase 3-1 交付目录。")
    original_records = inspect_inputs(PHASE / "CAD-Inputs/CAD-Input-Registry.json")
    prior = compare_list(PHASE / "manifests/Phase3-0-SHA256SUMS.txt", PHASE, "  ")
    rc3 = compare_list(RC3 / "manifest/SHA256SUMS.txt", RC3, "  ")
    before, after = [read_json(out / "reports" / f"冻结校验-{when}.log") for when in ("执行前", "执行后")]
    freeze = {"before": before, "after": after, "list_sha256": digest(FREEZE / "manifest/SHA256SUMS.txt"),
              "list_path": str(FREEZE / "manifest/SHA256SUMS.txt"),
              "command": "python -B BV-02/release/BV-02-Final-Freeze/tools/verify_freeze.py"}
    signed_zip = RC3 / "packages/BV02-Phase2-5-Final-RC3.zip"
    with zipfile.ZipFile(signed_zip) as archive:
        crc = archive.testzip()
        names = [name for name in archive.namelist() if name.endswith("SHA256SUMS.txt")]
        require(len(names) == 1, f"RC3 ZIP 的包内校验清单数量为 {len(names)}。")
        require(names[0].endswith("manifest/SHA256SUMS.txt"), "RC3 ZIP 包内校验清单位置异常。")
        prefix = names[0].removesuffix("manifest/SHA256SUMS.txt")
        rows = []
        for line in archive.read(names[0]).decode("utf-8-sig").splitlines():
            sha, name = line.split(maxsplit=1)
            relative = name.lstrip("*").removeprefix("./")
            actual = hashlib.sha256(archive.read(prefix + relative)).hexdigest()
            rows.append({"path": prefix + relative, "expected_sha256": sha, "actual_sha256": actual,
                         "status": "PASS" if actual == sha else "FAIL"})
    original_zip = RC3.parent / "packages" / signed_zip.name
    same_zip = original_zip.is_file() and digest(original_zip) == digest(signed_zip)
    historical = RC3 / "README.md"
    evidence = historical.read_text(encoding="utf-8")
    historical_status = all(text in evidence for text in ("134,112 B | 72,991 B | FAIL", "152,448 B | 66,420 B | FAIL"))
    passed = (all(item["status"] == "PASS" for item in prior + rc3 + rows) and
              all(copy["status"] == "PASS" for r in original_records for copy in r["copies"]) and
              before == after and not after["errors"] and crc is None and same_zip and historical_status)
    result = {"status": "PASS" if passed else "FAIL", "cad_inputs": original_records, "phase3_0_integrity": prior,
              "bv02_main_freeze": freeze, "bv02_rc3_freeze": rc3,
              "rc3_archive": {"path": str(signed_zip), "sha256": digest(signed_zip), "signed_original": str(original_zip),
                              "same_as_signed_original": same_zip, "crc_first_error": crc, "entry_checks": rows},
              "historical_chrome_js_heap": {"status": "FAIL" if historical_status else "UNVERIFIED",
                                           "source": str(historical), "growth_bytes": [134112, 152448],
                                           "limit_bytes": [72991, 66420]}}
    write_json(out / "reports/原件与冻结保护.json", result)
    print(f"原件及 Phase 3-0 {len(prior)} 项，BV-02 主冻结 {after['checksum_paths']} 项，RC3 冻结 {len(rc3)} 项、ZIP 内 {len(rows)} 项。{result['status']}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
