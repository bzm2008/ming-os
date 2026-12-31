"""The patch QA request cannot start an old integration or a publication."""
from pathlib import Path
import re

REQUEST = Path(__file__).with_name("request-2701")
FIRST = ("52930932591", "7be1c9349aed08e830cc1b31588b7b0448d8d989",
         "eab11d2b7972c965c686eda062f93a2ccb3fd5126d87f554e5e7601f083b31ab")


def request(path=REQUEST):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 160:
        raise ValueError("missing patch request")
    text = path.read_bytes().decode("ascii")
    if not re.fullmatch(r"[1-9][0-9]{5,15} [a-f0-9]{40} [a-f0-9]{64} [1-9][0-9]{8,9} (?:0[1-9]|[1-9][0-9])\n", text):
        raise ValueError("expected run, commit, ISO SHA256, byte count and retry 01-99")
    run, commit, digest, size, attempt = text.split()
    if not 1024**3 <= int(size) <= 4*1024**3 or any(a == b for a, b in zip((run, commit, digest), FIRST)):
        raise ValueError("expected a new post-integration01 image")
    return run, commit, digest, int(size), attempt


if __name__ == "__main__":
    print(*request())
