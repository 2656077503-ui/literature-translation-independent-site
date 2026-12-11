"""Add uses to a customer's existing code without issuing a replacement."""

from __future__ import annotations

import argparse
from getpass import getpass

from translation_cards import CardStore


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tier", choices=("1", "5", "10", "unlimited"), required=True)
    args = parser.parse_args()
    code = getpass("输入顾客原领取码（输入不回显）：").strip()
    result = CardStore().top_up(code, args.tier)
    remaining = result["remaining"]
    label = "不限次" if remaining is None else f"{remaining} 次"
    print(f"已更新原领取码；当前可用额度：{label}")


if __name__ == "__main__":
    main()
