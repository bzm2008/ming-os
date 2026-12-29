"""Reuse the exact-image Debian signed-cache audit for a fixed catalog target."""
import importlib.util
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from selection import APPS, require


def main(package):
    require(package in APPS, 'app')
    # The independently reviewed Debian index/closure checker verifies the
    # candidate ISO lists and archive identity. Only its root package differs.
    spec = importlib.util.spec_from_file_location('verified_debian_dependencies', '/dependencies.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.TARGETS = {package:(package,)}
    module.fetch(package)


if __name__ == '__main__':
    main(sys.argv[1])
