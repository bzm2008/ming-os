#!/usr/bin/python3 -I
"""Ming Backup desktop entry."""
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))


def main():
    parser = argparse.ArgumentParser(description="铭备 · 备份与恢复")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--migrate", action="store_const", const="migrate", dest="mode", help="从 Windows 迁移")
    modes.add_argument("--restore", action="store_const", const="restore", dest="mode", help="恢复备份")
    args = parser.parse_args()
    from gi.repository import GLib
    GLib.set_prgname("ming-migrate" if args.mode == "migrate" else "ming-backup")
    from backup_ui import launch
    return launch(args.mode or "backup")


if __name__ == "__main__":
    raise SystemExit(main())
