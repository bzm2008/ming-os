#!/usr/bin/env python3
"""Read accessible controls of the actual packaged Ruoheng start surfaces."""
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

s = importlib.util.spec_from_file_location("ordinary", Path(__file__).with_name("component-ordinary-a11y.py"))
O = importlib.util.module_from_spec(s)
s.loader.exec_module(O)
TITLE = "若蘅浏览器 · 起始页"
SEARCH = "搜索网页"
SKIP = "跳到搜索"
ASSIST = "打开若蘅助手"
ADD = "添加网站"
FAVORITES = "显示浏览器书签"
SYNTH = "MING QA PREVIOUS TAB 417"


def exercise(out):
    if (os.getuid() != 65534 or Path('/sys/fs/cgroup/memory.max').read_text().strip() != '4294967296'
            or sorted(p.name for p in Path('/sys/class/net').iterdir()) != ['lo']):
        raise RuntimeError("expected isolated 4 GiB browser container")
    out.mkdir(mode=0o700)
    p = out / "blank-profile"
    p.mkdir(mode=0o700)
    local = out / "previous.html"
    local.write_text(f"<!doctype html><meta charset=utf-8><title>{SYNTH}</title><p>{SYNTH}</p>")
    b = O.base_probe()
    t = O.Tree()
    # Genuine blank profile, native packaged policies, no start URL or preloaded add-on.
    with (out / "browser.log").open("w") as log:
        proc = subprocess.Popen([b.BROWSER, "--no-remote", "--profile", str(p)],
                                stdout=log, stderr=log)
    def owned_title(title):
        choices = []
        for row in b.cmd("wmctrl", "-lp").splitlines():
            fields = row.split(None, 4)
            if (len(fields) == 5 and title in fields[4] and fields[2].isdigit()
                    and b.process_ancestry(int(fields[2]), proc.pid)):
                choices.append(fields[0])
        return choices[0] if len(choices) == 1 else None

    def app():
        for node in t.children(O.REGISTRY):
            try:
                if b.process_ancestry(t.app_pid(node), proc.pid):
                    return node
            except t.GLib.Error:
                continue

    try:
        target = O.poll(lambda: owned_title(TITLE), 80, "first launch lacked branded window")
        b.cmd("wmctrl", "-ia", target)
        def active():
            m = re.search(r"0x[0-9a-f]+", b.cmd("xprop", "-root", "_NET_ACTIVE_WINDOW"), re.I)
            return m and int(m[0], 16) == int(target, 16)
        O.poll(active, 8, "Ruoheng did not become foreground")

        def input_(*args):
            if not active():
                raise RuntimeError("refusing input outside the verified browser window")
            b.cmd("xdotool", *args)

        def key(chord):
            input_("key", "--clearmodifiers", chord)

        sentinel = O.poll(app, 36, "no scoped AT-SPI browser")
        observations = set()
        def surface(require_extension=False):
            for doc in O.walk(t.children, sentinel, 700):
                try:
                    if t.role(doc) not in {"document web", "document frame"} or t.name(doc) != TITLE:
                        continue
                    hit = {}
                    buttons = {"push button", "toggle button"}
                    roles = {SKIP: {"link"}, SEARCH: {"entry", "text"}, ASSIST: buttons,
                             ADD: buttons, FAVORITES: buttons}
                    try:
                        attrs = t.call(doc, "org.a11y.atspi.Document", "GetAttributes", None, "(a{ss})")[0]
                    except t.GLib.Error:
                        attrs = {}
                    values = tuple(attrs.values())
                    source = ("extension" if any(uri.startswith("moz-extension://") and
                              uri.endswith("/start/index.html") for uri in values)
                              else "fallback" if "file:///usr/share/ming-os/homepage/index.html" in values
                              else "unclassified")
                    for node in O.walk(t.children, doc, 260):
                        name = t.name(node)
                        if name in roles and t.role(node) in roles[name]:
                            hit[name] = node
                    if {SKIP, SEARCH} <= hit.keys():
                        observations.add((source, tuple(sorted(hit))))
                        if not require_extension or {ASSIST, ADD, FAVORITES} <= hit.keys():
                            return hit, source
                except t.GLib.Error:
                    continue

        def read(label, *, extension=False):
            O.poll(lambda: owned_title(TITLE) == target, 30, label + " branded title missing")
            observations.clear()
            try:
                hit, source = O.poll(lambda: surface(extension), 22, label + " expected controls absent")
            except RuntimeError as exc:
                print("MING_QA_BROWSER_START_PARTIAL " + json.dumps({
                    "phase": label, "candidates": sorted(observations),
                    "error": str(exc),
                }, ensure_ascii=False), flush=True)
                if not extension or not observations:
                    raise
                # On a real branded-but-incomplete new tab, still independently
                # prove the keyboard path and later Home; fail the overall gate.
                hit, source = O.poll(surface, 10, label + " core accessibility absent on retry")
            complete = not extension or {ASSIST, ADD, FAVORITES} <= hit.keys()
            print("MING_QA_BROWSER_START_SURFACE " + json.dumps({
                "phase": label, "controls": sorted(hit), "variant": source,
                "required_extension_controls": bool(complete) if extension else None,
                "scope": "Debian 13 4 GiB component, not stock VM",
            }, ensure_ascii=False), flush=True)
            for _ in range(35):
                if t.focused(hit[SKIP]):
                    break
                key("Tab")
                time.sleep(.13)
            else:
                raise RuntimeError(label + " Tab did not reach the skip link")
            key("Return")
            O.poll(lambda: t.focused(hit[SEARCH]), 8, label + " skip link did not focus search")
            print("MING_QA_BROWSER_START_FOCUS " + label + " skip-to-search", flush=True)
            return complete

        read("first-launch")
        key("ctrl+l")
        input_("type", "--clearmodifiers", "--", local.as_uri())
        key("Return")
        O.poll(lambda: owned_title(SYNTH) == target, 25, "previous tab was not reached")
        key("ctrl+t")
        new_tab_ok = read("new-tab", extension=True)
        key("ctrl+shift+Tab")
        O.poll(lambda: owned_title(SYNTH) == target, 18, "did not return to previous synthetic tab")
        key("alt+Home")
        read("home")
        if not new_tab_ok:
            raise RuntimeError("new tab lacks the required extension controls")
        print("MING_QA_BROWSER_START_COMPONENT_PASS", flush=True)
    finally:
        b.stop(proc)
        for line in (out / "browser.log").read_text(errors="replace").splitlines()[-8:]:
            print("browser-diagnostic: " + line[:260], flush=True)


if __name__ == "__main__":
    exercise(Path(sys.argv[1]).resolve())
