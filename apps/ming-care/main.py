#!/usr/bin/python3 -I
"""Desktop entry for Ming Care and Ming Monitor."""
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--monitor", action="store_true", default=Path(sys.argv[0]).name == "ming-monitor")
    parser.add_argument("--page", choices=("home", "check", "cleanup", "startup", "devices", "security", "vault",
                                          "windows", "processes", "resources"))
    args = parser.parse_args()
    if args.monitor and args.page == "check":
        parser.error("请使用铭卫检查软件包。")
    from ui import launch
    return launch(args.monitor, args.page)


if __name__ == "__main__":
    raise SystemExit(main())
