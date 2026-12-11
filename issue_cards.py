"""Issue one unique pickup code per customer; keep the output file private."""

from __future__ import annotations

import argparse
import csv
from pathlib import Path

from translation_cards import CardStore, code_hash, new_code


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tier", choices=("1", "5", "10", "unlimited"), required=True)
    parser.add_argument("--quantity", type=int, default=1)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not 1 <= args.quantity <= 500:
        parser.error("quantity must be between 1 and 500")
    output = args.output.resolve()
    if output.exists():
        parser.error("output already exists")
    if not output.parent.is_dir():
        parser.error("output directory does not exist")
    if Path(__file__).resolve().parent in output.parents:
        parser.error("write usable codes outside this public repository")

    codes = [new_code() for _ in range(args.quantity)]
    uses = None if args.tier == "unlimited" else int(args.tier)
    rows = [{"code_hash": code_hash(code), "total_uses": uses,
             "remaining_uses": uses, "enabled": True} for code in codes]
    CardStore().request("POST", "/lit_public_translation_cards", rows)
    with output.open("x", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(("额度", "独立领取码"))
        writer.writerows((args.tier, code) for code in codes)
    print(f"已生成 {len(codes)} 个互不相同的领取码；明码仅保存在 {output}")


if __name__ == "__main__":
    main()
