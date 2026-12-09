#!/usr/bin/env python3
"""One opt-in outward smoke query using public Beijing city-centre coordinates.

Run only in authorized networked QA, after isolated tests. It sends neither
the current runner's location nor any private/account data.
"""
from pathlib import Path
import runpy
import time
import sys
import urllib.error

if len(sys.argv) != 2:
    raise SystemExit("usage: check-public-weather.py ROOT_OF_EXACT_CANDIDATE")

candidate = Path(sys.argv[1]).resolve()
weather = runpy.run_path(str(candidate / "assets/ming-glance-weather.py"))
try:
    report = weather["fetch_observation"](weather["CITIES"]["北京"], "北京")
except urllib.error.HTTPError as e:
    print(f"MING_QA_PUBLIC_WEATHER unavailable http_status={e.code}")
    raise SystemExit(1) from None
except (OSError, ValueError, TypeError) as e:
    print(f"MING_QA_PUBLIC_WEATHER unavailable class={type(e).__name__}")
    raise SystemExit(1) from None

if not report:
    raise SystemExit("MING_QA_PUBLIC_WEATHER no recent observation for public Beijing test area")
age = time.time() - report["observed_at"]
if not -300 <= age < weather["STALE_SECONDS"]:
    raise SystemExit("MING_QA_PUBLIC_WEATHER observation returned but not fresh")
assert report["city"] == "北京" and report["source"].startswith(weather["SOURCE"])
assert -120 < report["temperature_c"] < 100
print("MING_QA_PUBLIC_WEATHER pass coarse_public_city=true fresh_observation=true no_account=true")
