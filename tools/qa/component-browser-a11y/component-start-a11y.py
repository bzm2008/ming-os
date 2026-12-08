#!/usr/bin/env python3
"""Read accessible controls of the actual packaged Ruoheng start surfaces."""
import importlib.util
import hashlib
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
        allowed_names = {SKIP, SEARCH, ASSIST, ADD, FAVORITES}
        buttons = {"button", "push button", "toggle button"}
        roles = {SKIP: {"link"}, SEARCH: {"entry", "text", "search box"},
                 ASSIST: buttons, ADD: buttons, FAVORITES: buttons}

        def descendants(root):
            def children(node):
                try:
                    return t.children(node)
                except t.GLib.Error:
                    return []
            return O.walk(children, root, 750)

        def surfaces():
            found = {}
            for doc in descendants(sentinel):
                try:
                    if t.role(doc) not in {"document web", "document frame"} or t.name(doc) != TITLE:
                        continue
                    hit, discovered = {}, {}
                    try:
                        attrs = t.call(doc, "org.a11y.atspi.Document", "GetAttributes", None, "(a{ss})")[0]
                    except t.GLib.Error:
                        attrs = {}
                    values = tuple(attrs.values())
                    source = ("extension" if any(uri.startswith("moz-extension://") and
                              uri.endswith("/start/index.html") for uri in values)
                              else "fallback" if "file:///usr/share/ming-os/homepage/index.html" in values
                              else "unclassified")
                    for node in descendants(doc):
                        name = t.name(node)
                        if name not in allowed_names:
                            continue
                        role = t.role(node)
                        discovered.setdefault(name, set()).add(role)
                        if role in roles[name]:
                            hit[name] = node
                    if {SKIP, SEARCH} <= hit.keys():
                        found[doc] = (source, hit, discovered)
                except t.GLib.Error:
                    continue
            return found

        def screenshot(label):
            if not active() or owned_title(TITLE)!=target:
                return
            try:
                jpg = out / (label + ".png")
                b.cmd("import", "-window", target, str(jpg))
                raw = b.cmd("tesseract", str(jpg), "stdout", "--psm", "11", "-l", "chi_sim+eng")
                normalized = "".join(raw.split())
                print("MING_QA_BROWSER_START_RENDER " + json.dumps({
                    "phase":label, "frame_sha256":hashlib.sha256(jpg.read_bytes()).hexdigest(),
                    "visible_names":sorted(x for x in allowed_names if x in normalized),
                }, ensure_ascii=False), flush=True)
            except (subprocess.SubprocessError, OSError) as exc:
                print("MING_QA_BROWSER_START_RENDER_UNAVAILABLE "+type(exc).__name__, flush=True)

        def panel_words(label):
            if not active() or owned_title(TITLE)!=target:
                return set()
            path = out / ("panel-" + label + ".png")
            b.cmd("import", "-window", target, str(path))
            raw = b.cmd("tesseract", str(path), "stdout", "--psm", "11", "-l", "chi_sim+eng")
            normalized = "".join(raw.split())
            words = {x for x in ("网页助手", "授权当前页", "发送问题", "没有打开若蘅") if x in normalized}
            print("MING_QA_BROWSER_PANEL_RENDER " + json.dumps({
                "phase":label, "frame_sha256":hashlib.sha256(path.read_bytes()).hexdigest(),
                "visible_names":sorted(words),
            }, ensure_ascii=False), flush=True)
            return words

        def read(label, *, extension=False, open_assistant=False):
            O.poll(lambda: owned_title(TITLE) == target, 30, label + " branded title missing")
            candidates = O.poll(lambda: surfaces() or None, 20, label + " accessible controls absent")
            screenshot(label)
            # Multiple same-title documents may coexist. Do not select the
            # first document in the tree: prove the skip link receives focus
            # under the verified foreground window, then select its document.
            chosen = []
            for i in range(42):
                if i in (12, 27):
                    key("F6")
                if i in (8, 23, 38):
                    candidates = surfaces() or candidates
                chosen = []
                for doc, (source, hit, discovered) in candidates.items():
                    try:
                        if t.focused(hit[SKIP]):
                            chosen.append((doc, source, hit, discovered))
                    except t.GLib.Error:
                        continue
                if len(chosen) == 1:
                    break
                key("Tab")
                time.sleep(.12)
            if len(chosen) != 1:
                print("MING_QA_BROWSER_START_PARTIAL " + json.dumps({
                    "phase": label, "candidates": [
                        {"variant": source, "roles": {k: sorted(v) for k, v in seen.items()}}
                        for source, _, seen in candidates.values()
                    ], "error":"no unique focused document",
                }, ensure_ascii=False), flush=True)
                return False
            doc, source, hit, seen = chosen[0]
            key("Return")
            O.poll(lambda: t.focused(hit[SEARCH]), 8, label + " skip link did not focus search")
            # Re-read this exact document after focus, not another same-title tab.
            source, hit, seen = surfaces().get(doc, (source, hit, seen))
            exclusive = {ASSIST, ADD, FAVORITES} <= hit.keys()
            # In the stock file fallback all three are hidden. This confirms
            # extension-only controls while retaining exact URL uncertainty.
            complete = not extension or (source != "fallback" and exclusive)
            variant = "extension-controls" if source == "unclassified" and exclusive else source
            print("MING_QA_BROWSER_START_SURFACE " + json.dumps({
                "phase": label, "controls": sorted(hit), "roles": {k:sorted(v) for k,v in seen.items()},
                "variant": variant, "focus_proof": "skip-link then exact search entry",
                "required_extension_controls": bool(complete) if extension else None,
                "scope": "Debian 13 4 GiB component, not stock VM",
            }, ensure_ascii=False), flush=True)
            if open_assistant:
                if not exclusive:
                    return False
                # From the input, Shift+Tab should reach precisely the leaf
                # icon; never send to an unchecked keyboard target.
                key("Shift+Tab")
                O.poll(lambda: t.focused(hit[ASSIST]), 8, "assistant launch button did not receive focus")
                baseline_panel = panel_words("before")
                if "网页助手" in baseline_panel:
                    raise RuntimeError("assistant panel was already visible")
                key("Return")
                time.sleep(1.25)
                rendered = panel_words("after")

                def sidebar():
                    for frame in descendants(sentinel):
                        try:
                            if t.role(frame) not in {"document web", "document frame"} or t.name(frame) != "若蘅":
                                continue
                            found = set()
                            for node in descendants(frame):
                                name = t.name(node)
                                if name == "网页助手" and t.role(node) == "heading":
                                    found.add("heading")
                                elif "授权当前页" in name and "工具栏" in name:
                                    found.add("authorization-copy")
                                elif name == "发送问题" and t.role(node) in buttons:
                                    found.add("send-control")
                                if t.role(node) in {"paragraph", "text", "static"}:
                                    try:
                                        arg = t.GLib.Variant("(ii)", (0,-1))
                                        body = t.call(node, "org.a11y.atspi.Text", "GetText", arg, "(s)")[0]
                                    except t.GLib.Error:
                                        body = ""
                                    if "授权当前页" in body and "工具栏" in body:
                                        found.add("authorization-copy")
                            if found == {"heading", "authorization-copy", "send-control"}:
                                return sorted(found)
                        except t.GLib.Error:
                            continue
                try:
                    receipt = O.poll(sidebar, 12, "no complete sidebar AT-SPI receipt")
                    evidence = "at-spi"
                except RuntimeError:
                    rendered |= panel_words("settled")
                    if not {"网页助手", "授权当前页", "发送问题"} <= rendered:
                        raise RuntimeError("sidebar not positively observed after verified launch")
                    receipt = sorted(rendered)
                    evidence = "rendered UI only"
                print("MING_QA_BROWSER_SIDEBAR_OPEN " + json.dumps({
                    "observed": receipt, "evidence": evidence, "sent_ai_request": False,
                }), flush=True)
            return complete

        first_ok = read("first-launch")
        key("ctrl+l")
        input_("type", "--clearmodifiers", "--", local.as_uri())
        key("Return")
        O.poll(lambda: owned_title(SYNTH) == target, 25, "previous tab was not reached")
        key("ctrl+t")
        new_tab_ok = read("new-tab", extension=True)
        key("ctrl+shift+Tab")
        O.poll(lambda: owned_title(SYNTH) == target, 18, "did not return to previous synthetic tab")
        key("alt+Home")
        home_ok = read("home", open_assistant=True)
        if not (first_ok and new_tab_ok and home_ok):
            raise RuntimeError("one or more branded surfaces failed scoped focus or extension-control assertions")
        print("MING_QA_BROWSER_START_COMPONENT_PASS", flush=True)
    finally:
        b.stop(proc)
        for line in (out / "browser.log").read_text(errors="replace").splitlines()[-8:]:
            print("browser-diagnostic: " + line[:260], flush=True)


if __name__ == "__main__":
    exercise(Path(sys.argv[1]).resolve())
