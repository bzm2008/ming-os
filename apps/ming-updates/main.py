#!/usr/bin/python3 -I
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import updates


def main():
    args = sys.argv[1:]
    if args == ['--later']:
        updates.defer()
        return 0
    if args == ['--check']:
        return updates.check(manual=True)
    if args == ['--conclude']:
        return updates.conclude()
    if args == ['--local']:
        return updates.check(local_only=True)
    if args == ['--watch']:
        return updates.watch()
    if args:
        return 2
    from ui import launch
    return launch()


if __name__ == '__main__':
    raise SystemExit(main())
