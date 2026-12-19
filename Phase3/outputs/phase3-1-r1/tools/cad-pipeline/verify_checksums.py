"""验证正式交付中的文件、完整覆盖范围和 SHA-256。"""

import argparse
import re
from pathlib import Path

from common import DELIVERY, digest, require


def verify(out, checksum_list):
    seen = set()
    for line in checksum_list.read_text(encoding="utf-8").splitlines():
        expected, relative = line.split("  ", 1)
        path = (out / relative).resolve()
        require(re.fullmatch(r"[0-9a-f]{64}", expected) and path.is_relative_to(out) and path != checksum_list and path not in seen,
                f"SHA-256 清单包含无效或重复条目 {relative}。")
        require(path.is_file() and digest(path) == expected, f"SHA-256 不一致或文件缺失 {relative}。")
        seen.add(path)
    actual = {p.resolve() for p in out.rglob("*") if p.is_file() and p.resolve() != checksum_list}
    require(seen == actual, "交付文件集合与校验清单不同。")
    return len(seen)


def main():
    parser = argparse.ArgumentParser(description="核对交付文件 SHA-256 和文件覆盖范围。")
    parser.add_argument("--out", type=Path, default=DELIVERY)
    out = parser.parse_args().out.resolve()
    count = verify(out, out / "manifests/Phase3-1-SHA256SUMS.txt")
    print(f"{count} 项 SHA-256 通过。")


if __name__ == "__main__":
    main()
