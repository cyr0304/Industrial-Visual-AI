"""校验人工审批记录与样片、配置和产品版本之间的绑定。"""

import re
from datetime import date, datetime, timedelta, timezone


class ApprovalError(ValueError):
    pass


def check_approval(record, *, purpose, config, artifact_sha256, today=None):
    today = today or datetime.now(timezone(timedelta(hours=8))).date()
    if not isinstance(record, dict):
        raise ApprovalError("缺少可核验的书面审批记录。")
    expected = {"purpose": purpose, "decision": "批准", "product_id": config["product_id"],
                "product_revision": config["product_revision"], "input_sha256": config["input_sha256"],
                "template": config["template"], "artifact_sha256": artifact_sha256}
    for key, value in expected.items():
        if record.get(key) != value or type(record[key]) is not type(value):
            raise ApprovalError(f"审批记录失配。{key}")
    for field in ("approval_id", "approved_by", "source_ref"):
        value = record.get(field)
        if not isinstance(value, str) or not value.strip():
            raise ApprovalError(f"缺少审批记录字段。{field}")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", record["approval_id"]):
        raise ApprovalError("审批编号格式不符。")
    try:
        signed = date.fromisoformat(record["signed_on"])
        expiry = date.fromisoformat(record["valid_through"])
    except (KeyError, TypeError, ValueError) as error:
        raise ApprovalError("审批日期或有效期格式不符。") from error
    if not signed <= today <= expiry:
        raise ApprovalError("审批记录尚未生效或已过期。")
    if purpose == "technical-review" and record.get("full_length_review") is not True:
        raise ApprovalError("尚未登记逐片全片审查。")
    return {key: record[key] for key in (*expected, "approval_id", "approved_by", "source_ref",
                                         "signed_on", "valid_through")}
