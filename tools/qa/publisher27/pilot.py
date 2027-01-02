"""Exercise the real GTK detail actions. Synthetic RAM-only guest only."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from unittest.mock import patch

import gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gtk, GLib
import publisher27 as channel
import publisher_ui27 as ui

TARGETS = {"com.github.huluti.Curtail": "curtail", "se.sjoerd.Graphs": "graphs"}


def event(kind, **details):
    print("MING_PUBLISHER27", json.dumps(dict(event=kind, **details)), flush=True)


def command(*args):
    return subprocess.check_output(args, universal_newlines=True, stderr=subprocess.DEVNULL, timeout=10).strip()


def wait_for(pane, choices, timeout):
    deadline = time.monotonic() + timeout
    context = GLib.MainContext.default()
    while time.monotonic() < deadline:
        while context.pending():
            context.iteration(False)
        body = pane.get_child()
        if isinstance(body, Gtk.Viewport):
            body = body.get_child()
        row = body.get_first_child()
        messages = []
        while row:
            if isinstance(row, Gtk.Button):
                if row.get_label() in choices:
                    return row
                if row.get_label() == "返回":
                    raise RuntimeError("Review failed: " + " ".join(messages)[-240:])
            if isinstance(row, Gtk.Label):
                messages.append(row.get_label())
            row = row.get_next_sibling()
        time.sleep(0.025)
    raise TimeoutError(str(choices))


def install(app_id, stages):
    win = Gtk.Window(default_width=900, default_height=700)
    pane = ui.widget(app_id)
    win.set_child(pane)
    win.present()
    records = []
    actual = channel.apply

    def observe(plan, *, confirmed):
        event("review", app_id=app_id, action=plan["action"], url=plan["source"],
              fingerprint=plan["fingerprint"], remote=plan["remote"],
              target=plan.get("target"), runtime_commit=plan.get("runtime_commit"))
        try:
            result = actual(plan, confirmed=confirmed)
        except Exception as exc:
            event("apply_error", error=type(exc).__name__, message=str(exc)[:300])
            raise
        records.append(result)
        event("applied", **result)
        return result

    with patch.object(channel, "apply", observe):
        for index, stage in enumerate(stages):
            wait_for(pane, ["检查软件源与安装计划"], 12).emit("clicked")
            if not index:
                wait_for(pane, ["取消"], 85).emit("clicked")
                assert not records
                event("cancel", app_id=app_id)
                wait_for(pane, ["检查软件源与安装计划"], 12).emit("clicked")
            wait_for(pane, [ui.ACTIONS[stage]], 90).emit("clicked")
            expected = "打开" if stage in ("install", "update") else "检查软件源与安装计划"
            wait_for(pane, [expected], 390)
            assert len(records) == index + 1
    win.destroy()
    record = records[-1]
    if stages == ["runtime"]:
        assert record["type"] == "runtime"
        return record
    assert record["app_id"] == app_id
    assert command("flatpak", "info", "--user", "--show-commit", app_id) == record["commit"]
    reviewed = channel.review(app_id)
    assert reviewed["action"] == "current"
    event("no_update", app_id=app_id, current_commit=record["commit"], actual_update=False)
    return record


def visible(app):
    ids = command("xdotool", "search", "--onlyvisible", "--class", app).splitlines()
    for window in ids:
        info = command("xwininfo", "-id", window)
        values = {key.strip(): value.strip() for key, sep, value in
                  (line.partition(":") for line in info.splitlines()) if sep}
        if int(values["Width"]) > 150 and int(values["Height"]) > 80:
            return window, int(values["Width"]), int(values["Height"])


def offline(record):
    app_id = record["app_id"]
    name = TARGETS[app_id]
    target = Path.home() / ".var/app" / app_id / "data/publisher-test.txt"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("synthetic document " + app_id)
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    for attempt in range(2):
        started = time.monotonic()
        channel.fp.launch_app(record)
        window = None
        for _ in range(80):
            try:
                window = visible(name)
                if window and app_id in command("flatpak", "ps", "--columns=application").splitlines():
                    break
            except subprocess.CalledProcessError:
                pass
            time.sleep(0.25)
        else:
            raise RuntimeError("No matching visible window and Flatpak process for " + app_id)
        event("visible", app_id=app_id, iteration=attempt+1, width=window[1], height=window[2],
              ms_to_window=int(1000 * (time.monotonic()-started)), renderer="cairo", offline=True)
        command("xdotool", "windowactivate", "--sync", window[0], "key", "ctrl+q")
        for _ in range(45):
            if app_id not in command("flatpak", "ps", "--columns=application").splitlines():
                break
            time.sleep(0.2)
        else:
            raise RuntimeError("Application did not exit normally")
    channel.fp.remove_app(record)
    assert not any(r["app_id"] == app_id for r in channel.fp.list_apps())
    assert hashlib.sha256(target.read_bytes()).hexdigest() == digest
    event("uninstalled", app_id=app_id, data_preserved=digest)


def main():
    assert os.getuid() == 1000 and os.uname().nodename == "publisher-lab"
    assert Path("/proc/1/cmdline").read_bytes().find(b"/init") >= 0
    Gtk.init()
    event("begin", stage=sys.argv[1], version=command("flatpak", "--version"))
    if sys.argv[1] == "online":
        assert not channel.fp.list_apps()
        for index, app in enumerate(TARGETS):
            install(app, ["install"] if index else ["source", "runtime", "install"])
    elif sys.argv[1] == "offline":
        assert not command("ip", "-o", "route", "show")
        items = channel.fp.list_apps()
        assert sorted(x["app_id"] for x in items) == sorted(TARGETS)
        for item in items:
            offline(item)
    else:
        raise ValueError("unknown stage")


if __name__ == "__main__":
    main()
