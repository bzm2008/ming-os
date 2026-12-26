#!/usr/bin/python3 -I
"""Expose only the 26.4.5 Settings contract and a network event in the lab."""
import json
from pathlib import Path
import sys


def legacy(state):
    data = dict(state)
    if state["state"] in ("checking", "waiting_server"):
        data["state"] = "waiting_network"
    elif state["state"] == "manual":
        data.update(state="failed", error="已选择手动时间，自动校时已关闭。")
    elif state["state"] == "unsupported":
        data.update(state="failed", error="系统缺少网络校时服务。")
    return data


def handle(clock, args):
    if args == ["status", "--json"]:
        print(json.dumps(legacy(clock.snapshot()), ensure_ascii=False))
        return 0
    if args not in (["sync"], ["event"]):
        return 2
    state = clock.snapshot()
    # A manual selection always wins, even if a stale enablement symlink remains.
    if not state["automatic"] or state["state"] in ("unsupported", "dbus_unavailable"):
        if args == ["event"]:
            return 0
        raise clock.ClockError(legacy(state).get("error", "自动校时不可用。"))
    return clock.main(args)


if __name__ == "__main__":
    if Path("/sys/class/dmi/id/product_name").read_text().strip() != "MingQALegacyClock":
        raise SystemExit(2)
    sys.path.insert(0, "/var/lib/ming-legacy-clock-lab")
    import guest
    guest.guard()
    import clock
    try:
        raise SystemExit(handle(clock, sys.argv[1:]))
    except clock.ClockError as error:
        print(error, file=sys.stderr)
        raise SystemExit(1)
