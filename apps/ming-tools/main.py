#!/usr/bin/python3 -I
"""Ming Tools desktop entry. Resolve the installed symlink before importing siblings."""
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))


def parse(argv):
    parser = argparse.ArgumentParser(description="打开 Ming 常用工具")
    parser.add_argument("--page", choices=("notes", "calendar", "photos", "video", "archive", "print"))
    parser.add_argument("files", nargs="*", type=Path)
    args = parser.parse_args(argv)
    if not args.page and args.files:
        import media
        first = args.files[0]
        if first.suffix.lower() in media.VIDEOS:
            args.page = "video"
        elif first.is_dir() or first.suffix.lower() in media.IMAGES:
            args.page = "photos"
        else:
            args.page = "archive"
    return args.page or "notes", [p.absolute() for p in args.files]


if __name__ == "__main__":
    page, files = parse(sys.argv[1:])
    # Use one stable X11 class even when started via a script or a symlink.
    # The currently selected tool is tracked separately inside that window.
    from gi.repository import GLib
    GLib.set_prgname("ming-tools")
    from ui import launch
    raise SystemExit(launch(page, files))
