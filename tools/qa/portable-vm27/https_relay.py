"""Saber-only variant of the audited permit-bound daily QEMU TLS stream."""
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "daily-upgrade27"))
    import https_relay
    https_relay.HOSTS = ("api.github.com", "release-assets.githubusercontent.com")
    try:
        https_relay.forward(*sys.argv[1:])
    except Exception:
        raise SystemExit(1) from None
