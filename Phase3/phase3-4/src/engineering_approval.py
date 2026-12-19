"""登记自建阀门的工程签认并校验关联配置，输出独立审批凭据。"""

import argparse
import json
import math
import sys
from pathlib import Path

from approvals import ApprovalError, check_approval
from video_job import ROOT, WORK, digest, load, now

REFERENCE = ROOT / "tests/fixtures/engineering-cases.json"
APPROVALS = WORK / "approvals/engineering"


def positive_number(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def validate_engineering(design, config, record, artifact, today=None):
    template = config["template"]
    if template not in {"operation", "cutaway"}:
        raise ApprovalError("只登记运动和固定剖面的工程签认。")
    if (config["product_id"], config["product_revision"], config["input_sha256"]) != (
            design["product"], design["revision"], design["input_sha256"]):
        raise ApprovalError("当前签认入口仅接受该自建阀门版本。")
    binding = check_approval(record, purpose="engineering-config", config=config, artifact_sha256=artifact,
                             today=today)
    scope = record.get("scope")
    if scope != "自建夹具本机内部核验":
        raise ApprovalError("签认范围须明确为自建夹具本机内部核验。")
    if template == "operation":
        if (not positive_number(record.get("angle_tolerance_deg"))
                or not positive_number(record.get("overlap_tolerance_mm3"))
                or not isinstance(record.get("allowed_contacts"), list)):
            raise ApprovalError("须登记角度、穿插容差及允许接触。")
        specific = {key: record[key] for key in ("angle_tolerance_deg", "overlap_tolerance_mm3", "allowed_contacts")}
    else:
        if not positive_number(record.get("section_tolerance_mm")) or not isinstance(record.get("hidden_instances"), list):
            raise ApprovalError("须登记剖面容差和遮蔽实例清单。")
        if not isinstance(record.get("void_reference"), str) or not record["void_reference"].strip():
            raise ApprovalError("须引用批准的孔腔对照。")
        specific = {key: record[key] for key in ("section_tolerance_mm", "hidden_instances", "void_reference")}
    return {**binding, **specific, "scope": scope}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("signed_record", type=Path)
    args = parser.parse_args()
    try:
        design = load(REFERENCE)
        receipt = validate_engineering(design, load(args.config), load(args.signed_record), digest(REFERENCE))
        approval_id = receipt["approval_id"]
        APPROVALS.mkdir(parents=True, exist_ok=True)
        path = APPROVALS / (approval_id + ".json")
        with path.open("x", encoding="utf-8") as out:
            json.dump({"registered_at": now(), "approval": receipt,
                       "signed_record_sha256": digest(args.signed_record)}, out, ensure_ascii=False, indent=2)
            out.write("\n")
    except (KeyError, OSError, ValueError) as error:
        print(f"工程签认登记失败。{error}", file=sys.stderr)
        return 1
    print(f"工程签认已登记。{path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
