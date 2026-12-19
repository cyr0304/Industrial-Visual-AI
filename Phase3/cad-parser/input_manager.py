"""保存可追溯的只读 STEP 副本，检查 Part 21 头和外部引用线索。"""

import hashlib
import re
import shutil
from pathlib import Path


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def inspect_file(path, data):
    if path.suffix.lower() not in {".step", ".stp"}:
        raise ValueError("请提供 .step 或 .stp 文件。")
    if not data.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"ISO-10303-21;"):
        raise ValueError("未找到 ISO 10303-21 文件头。")
    if not data.rstrip().endswith(b"END-ISO-10303-21;"):
        raise ValueError("缺少 STEP 文件结束标记。")

    # 将注释和引号内容与语法符号分开，避免把文件名或描述当成实体。
    tokens = re.finditer(rb"/\*.*?\*/|'(?:[^']|'')*'|[A-Z][A-Z_0-9]*|[#;()]", data, re.I | re.S)
    headers = {}
    active = None
    depth = 0
    references = set()
    for token in tokens:
        value = token.group()
        upper = value.upper()
        if value.startswith(b"/*"):
            continue
        if active:
            if value == b"(":
                depth += 1
            elif value == b")":
                depth -= 1
            elif value.startswith(b"'"):
                headers[active].append(value[1:-1].replace(b"''", b"'").decode("latin-1"))
            elif value == b";" and depth == 0:
                active = None
            continue
        if upper in {b"FILE_SCHEMA", b"FILE_NAME", b"FILE_DESCRIPTION"}:
            active = upper.decode("ascii")
            headers[active] = []
        elif upper in {
            b"REFERENCE", b"DOCUMENT_FILE", b"APPLIED_DOCUMENT_REFERENCE",
            b"EXTERNALLY_DEFINED_ITEM", b"EXTERNALLY_DEFINED_REPRESENTATION",
            b"EXTERNALLY_DEFINED_CURVE", b"EXTERNALLY_DEFINED_SURFACE",
            b"EXTERNAL_SOURCE", b"EXTERNAL_IDENTIFICATION_ASSIGNMENT",
            b"APPLIED_EXTERNAL_IDENTIFICATION_ASSIGNMENT",
        }:
            references.add(upper.decode("ascii"))
    if not headers.get("FILE_SCHEMA"):
        raise ValueError("STEP 头缺少 FILE_SCHEMA。")
    return {
        "format": "ISO 10303-21",
        "header": headers,
        "crlf_count": data.count(b"\r\n"),
        "lf_normalized_bytes": len(data.replace(b"\r\n", b"\n")),
        "lf_normalized_sha256": sha256(data.replace(b"\r\n", b"\n")),
        "external_reference_signals": sorted(references),
    }


def register_input(path, originals, provenance):
    path = Path(path).resolve(strict=True)
    data = path.read_bytes()
    file_info = inspect_file(path, data)
    digest = sha256(data)
    if provenance.get("sha256") != digest:
        provenance = {}
    input_id = f"cad-{digest[:16]}"
    destination_dir = originals / input_id
    destination_dir.mkdir(parents=True, exist_ok=True)
    destination = destination_dir / path.name
    if path != destination and not destination.exists():
        with path.open("rb") as source, destination.open("xb") as target:
            shutil.copyfileobj(source, target)
    if sha256(destination.read_bytes()) != digest or sha256(path.read_bytes()) != digest:
        raise ValueError("输入文件与工作副本的 SHA-256 不一致。")
    # chmod 在 Windows 设置文件只读属性，后续解析只读此副本。
    destination.chmod(0o444)
    return {
        "input_id": input_id,
        "file_name": path.name,
        "original_path": str(path),
        "working_copy": str(destination),
        "sha256": digest,
        "size_bytes": len(data),
        "file_type": "STEP",
        "source_website": provenance.get("source_website", "UNKNOWN"),
        "product_type": provenance.get("product_type", "UNKNOWN"),
        "license_status": provenance.get("license_status", "UNKNOWN"),
        "geometry_import_status": "PENDING",
        "assembly_structure_status": "PENDING",
        "provenance": provenance,
        **file_info,
    }
