#!/usr/bin/python3 -I
"""Ming Share desktop entry point."""
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from ui import launch
    raise SystemExit(launch())
