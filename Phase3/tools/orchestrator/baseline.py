"""按既有清单只读核验上游正式交付。"""

import sys
from pathlib import Path

from config import PHASE, WORKSPACE, Blocked, digest, load, save

BASE1 = PHASE / "outputs/phase3-1-r1"
BASE2 = PHASE / "outputs/phase3-2-r1"
BV02 = WORKSPACE / "BV-02/release/BV-02-Final-Freeze"
RC3 = WORKSPACE / "BV-02/phase2/phase2-5-web/phase2-5.5/release/BV02-Phase2-5-Final-Freeze"
LISTS = {
    "Phase 3-0": (PHASE / "manifests/Phase3-0-SHA256SUMS.txt", PHASE),
    "Phase 3-1 R1": (BASE1 / "manifests/Phase3-1-SHA256SUMS.txt", BASE1),
    "Phase 3-2 R1": (BASE2 / "manifests/Phase3-2-SHA256SUMS.txt", PHASE),
    "BV-02 主冻结": (BV02 / "manifest/SHA256SUMS.txt", BV02),
    "BV-02 展厅冻结": (RC3 / "manifest/SHA256SUMS.txt", RC3),
}


def verify(full=False):
    rows = {}
    for label, (listing, base) in LISTS.items():
        if not full and base in (BV02, RC3):
            continue
        seen = set()
        mismatches = []
        count = 0
        for line in listing.read_text(encoding="utf-8-sig").splitlines():
            expected, name = line.split(maxsplit=1)
            path = (base / name.lstrip("*")).resolve()
            if not path.is_relative_to(WORKSPACE) or path in seen:
                raise Blocked(f"上游清单路径无效或重复。{name}")
            seen.add(path)
            count += 1
            actual = digest(path) if path.is_file() else None
            if actual != expected:
                mismatches.append({"path": name, "expected": expected, "actual": actual})
        rows[label] = {"entries": count, "list_sha256": digest(listing), "mismatches": mismatches,
                       "status": "FAIL" if mismatches or not count else "PASS"}
    qa1 = load(BASE1 / "reports/Phase3-1-QA.json")
    qa2 = load(BASE2 / "reports/Phase3-2-QA.json")
    mapping = load(BASE2 / "test-results/生产地址复验.json")
    evidence = {"phase30": load(PHASE / "qa/phase3-0-verification.json")["status"],
                "phase31": sum(name != "限制和覆盖缺口" for name in qa1["gates"]), "phase32": qa2["passed"],
                "mapped_parts": sum(len(row["individuallyChecked"]) for row in mapping["samples"])}
    pass_qa = (evidence == {"phase30": "PASS", "phase31": 12, "phase32": 12, "mapped_parts": 24}
               and qa1["status"] == qa2["status"] == mapping["status"] == "PASS"
               and all(value == "PASS" for value in qa1["gates"].values()))
    return {"status": "PASS" if pass_qa and all(row["status"] == "PASS" for row in rows.values()) else "FAIL",
            "upstream": rows, "acceptance_evidence": evidence}


if __name__ == "__main__":
    result = verify(full=True)
    save(Path(sys.argv[1]), result)
    print(result, flush=True)
    sys.exit(result["status"] != "PASS")
