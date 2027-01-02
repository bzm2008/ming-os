"""One optional offline UI observation. No coordinates, keys, form values or screenshots."""
from pathlib import Path
import json
import os
import re
import time

ROOT = Path("/usr/local/lib/ming-qa-vendor")
BUILD = "2700-release-84ad76c9fafe-20261230T082013Z"
COMMIT = "84ad76c9fafe1da13b44617e6963f26f17b89466"
DIGEST = "916d1a8e08f33b0b6376d6fe99d30fe3e15ba680a03f7ebe50237ee8d7576a22"
HELP = ("帮助", "帮助(H)", "帮助(&H)", "Help", "_Help")
SETTINGS = ("设置", "设置…", "设置...", "Settings", "Settings…", "Settings...")
STATES = ("unavailable", "identity", "screen", "ambiguous", "unsupported", "modal", "consent",
          "inaccessible", "no-help", "no-settings", "changed", "timeout", "unrecognized",
          "settings-checked", "cannot-return")
COUNTS = ("frames", "bars", "toolbar", "buttons", "menu_controls", "help_labels", "eligible_help",
          "settings_labels", "visible_controls")
STEPS = ("cold-owner", "accessible", "menu", "settings", "local-panel", "samples", "returned")


class Hold(Exception):
    pass


def require(ok, name="identity"):
    if not ok:
        raise Hold(name)


def verified_renderer(rows):
    if len(rows) != 2:
        return False
    for row in rows:
        p, i = row["processes"], row["isolation"]
        if (row["state"] != "observed" or p["unavailable"] or p["incomplete_threads"] or p["sandbox_off"]
                or not (0 < p["renderer"] == p["renderer_both"] == i["renderer_tasks_all_both"])
                or i["tree_incomplete"] or i["unattributed_descendants"]):
            return False
    return True


def checked(data, tray):
    # Only finite state, two aggregate role observations and booleans can
    # leave the machine. Nothing read from the vendor UI is copied out.
    fields = {"state", "steps", "samples", "safe_return", "renderer_verified"}
    require(type(data) is dict and set(data) in (fields, fields | {"visible"}))
    if "visible" in data:
        item = data["visible"]
        require(type(item) is dict and set(item) == set(COUNTS)
                and all(type(n) is int and 0 <= n <= 384 for n in item.values())
                and item["eligible_help"] <= item["help_labels"] <= item["visible_controls"]
                and item["settings_labels"] <= item["visible_controls"])
    steps, rows = data["steps"], data["samples"]
    require(data["state"] in STATES and type(steps) is list and steps == list(STEPS[:len(steps)])
            and type(rows) is list and len(rows) <= 2 and type(data["safe_return"]) is bool
            and type(data["renderer_verified"]) is bool)
    before = -1000
    for row in rows:
        require(tray["checked_passive"]([row])[0]["state"] == "observed"
                and row["elapsed_ms"] >= before + 1000 and row["elapsed_ms"] <= 16000)
        before = row["elapsed_ms"]
    full = steps == list(STEPS)
    require((not rows or "local-panel" in steps) and ("samples" not in steps or len(rows) == 2)
            and full == (data["state"] == "settings-checked")
            and data["safe_return"] == ("menu" not in steps or full)
            and data["renderer_verified"] == (full and verified_renderer(rows)))
    return data


def shown(node, spi):
    return node.get_state_set().contains(spi.StateType.SHOWING)


def enabled(node, spi):
    state = node.get_state_set()
    return state.contains(spi.StateType.SHOWING) and state.contains(spi.StateType.SENSITIVE)


def app_for(spi, pid, deadline):
    desktop = spi.get_desktop(0)
    n = desktop.get_child_count()
    require(0 < n <= 64, "inaccessible")
    candidates = []
    for index in range(n):
        require(time.monotonic() < deadline, "timeout")
        app = desktop.get_child_at_index(index)
        if app and app.get_process_id() == pid:
            candidates.append(app)
    require(len(candidates) == 1, "ambiguous" if candidates else "inaccessible")
    return candidates[0]


def menu_role(node, spi):
    role = node.get_role()
    if role in (spi.Role.MENU, spi.Role.MENU_ITEM):
        return True
    # A toolbar's ordinary Help button may open a webpage. Only accept a
    # declared popup menu on the same toolbar and inspect its children.
    popup = getattr(spi.StateType, "HAS_POPUP", None)
    return (role in (spi.Role.PUSH_BUTTON, spi.Role.TOGGLE_BUTTON) and popup is not None
            and node.get_state_set().contains(popup))


def scan(spi, app, pid, deadline, panel=False, counts=None):
    role = spi.Role
    pending = [(app, False, False)]
    tally = counts if counts is not None else dict.fromkeys(COUNTS, 0)
    visits, help_items, options, panels = 0, [], [], []
    while pending:
        require(time.monotonic() < deadline and visits < 384, "timeout")
        visits += 1
        node, under_bar, under_help = pending.pop()
        if node is None:
            continue
        kind = node.get_role()
        if kind in (role.PASSWORD_TEXT, role.TEXT, role.ENTRY, role.LINK, role.IMAGE):
            continue
        require(node.get_process_id() == pid, "changed")
        visible = shown(node, spi)
        if visible:
            tally["visible_controls"] += 1
            tally["frames"] += int(kind == role.FRAME)
            tally["toolbar"] += int(kind == role.TOOL_BAR)
            tally["bars"] += int(kind == role.MENU_BAR)
            tally["buttons"] += int(kind in (role.PUSH_BUTTON, role.TOGGLE_BUTTON))
            tally["menu_controls"] += int(kind in (role.MENU, role.MENU_ITEM))
            if (kind in (role.ALERT, role.DIALOG) or node.get_state_set().contains(spi.StateType.MODAL)):
                raise Hold("modal")
            if not panel and kind in (role.CHECK_BOX, role.RADIO_BUTTON):
                raise Hold("consent")
            if kind in (role.PUSH_BUTTON, role.LABEL, role.MENU_ITEM, role.MENU, role.TOGGLE_BUTTON):
                label = node.get_name() or ""
                require(not re.search(r"协议|同意|授权|隐私政策|accept|consent|agreement|authorize",
                                      label, flags=re.I), "consent")
                tally["help_labels"] += int(label in HELP)
                tally["settings_labels"] += int(label in SETTINGS)
                if under_bar and label in HELP and menu_role(node, spi) and enabled(node, spi):
                    tally["eligible_help"] += 1
                    help_items.append(node)
                    under_help = True
                if kind == role.MENU_ITEM and under_help and label in SETTINGS and enabled(node, spi):
                    options.append(node)
            if panel and kind == role.FRAME and node.get_name() in (
                    "设置", "WorkBuddy 设置", "设置 - WorkBuddy", "WorkBuddy - 设置", "Settings",
                    "WorkBuddy Settings", "Settings - WorkBuddy", "WorkBuddy - Settings"):
                panels.append(node)
        n = node.get_child_count()
        require(0 <= n <= 96, "unsupported")
        for index in range(n):
            pending.append((node.get_child_at_index(index), under_bar or kind in (role.MENU_BAR, role.TOOL_BAR), under_help))
    require(len(help_items) <= 1 and len(options) <= 1 and len(panels) <= 1, "ambiguous")
    return help_items, options, panels


def activate(node, spi, pid, step, guard):
    require(step in ("menu", "settings"), "unsupported")
    labels = HELP if step == "menu" else SETTINGS
    permitted = ("click", "activate", "press", "show menu") if step == "menu" else ("click", "activate", "press")
    guard()
    node.clear_cache()
    require(node.get_process_id() == pid and node.get_name() in labels
            and (menu_role(node, spi) if step == "menu" else node.get_role() == spi.Role.MENU_ITEM)
            and enabled(node, spi), "changed")
    action = node.get_action_iface()
    require(action and action.get_n_actions() == 1 and action.get_action_name(0) in permitted, "unsupported")
    require(action.do_action(0), "unsupported")


def visible(run, pid):
    ids = re.findall(r"0x[0-9a-fA-F]+", run("xprop", "-root", "_NET_CLIENT_LIST"))
    owned = {int(x) for x in run("xdotool", "search", "--onlyvisible", "--pid", str(pid),
                                  allowed=(0, 1)).splitlines() if x.isdecimal()}
    return {int(x, 16) for x in ids if int(x, 16) in owned}


def observe(probe, check, owner, sample, spi, tray):
    result = dict(state="unavailable", steps=[], samples=[], renderer_verified=False, safe_return=True)
    steps = result["steps"]
    deadline = time.monotonic() + 16
    try:
        require(probe.phase == "reopen" and probe.stage == "closed" and probe.app == "workbuddy"
                and probe.digest == DIGEST and Path(__file__) == ROOT / "buddy_settings.py")
        tray["_trusted"](Path(__file__))
        build = json.loads(Path("/etc/ming-os-build.json").read_bytes())
        require(build["source_commit"] == COMMIT and build["build_id"] == BUILD)
        session, _, _ = tray["_guard"](probe, check, visible=True)
        pid, wid = int(sample[0]), int(sample[1], 16)
        run = check["run"]
        prior = probe.passive
        require(prior and len(prior.rows) == 5 and all(r["state"] == "observed" for r in prior.rows))
        require(prior.owner == pid and prior.window == sample[:2] and prior.before[pid][1] == tray["MAIN"])

        def guard():
            require(time.monotonic() < deadline, "timeout")
            probe.require_offline()
            require(set(os.listdir("/sys/class/net")) == {"lo"} and owner["focused_agent"]() is None
                    and owner["session"](probe.bus)[1] is False and probe.running().get(pid) == tray["MAIN"]
                    and tray["_proc"](pid)[0] == prior.before[pid][0]
                    and run("xdotool", "getwindowpid", str(wid)) == str(pid), "changed")

        guard()
        require(visible(run, pid) == {wid} and run("xdotool", "getactivewindow") == str(wid), "screen")
        steps.append("cold-owner")
        app = app_for(spi, pid, deadline)
        steps.append("accessible")
        result["visible"] = dict.fromkeys(COUNTS, 0)
        help_items, choices, _ = scan(spi, app, pid, deadline, counts=result["visible"])
        require(len(help_items) == 1 and not choices, "no-help")
        stable = scan(spi, app, pid, deadline)
        require(stable[0] == help_items and not stable[1], "changed")
        steps.append("menu")
        result["safe_return"] = False
        activate(help_items[0], spi, pid, "menu", guard)
        time.sleep(.5)
        help_items, choices, _ = scan(spi, app, pid, deadline)
        require(len(choices) == len(help_items) == 1 and visible(run, pid) == {wid}, "no-settings")
        steps.append("settings")
        activate(choices[0], spi, pid, "settings", guard)
        time.sleep(1.5)
        guard()
        _, _, panels = scan(spi, app, pid, deadline, panel=True)
        ids = visible(run, pid)
        require(len(ids) == 2 and wid in ids and len(panels) == 1, "unrecognized")
        target, = ids - {wid}
        steps.append("local-panel")
        for _ in range(2):
            guard()
            require(visible(run, pid) == ids and run("xdotool", "getactivewindow") == str(target)
                    and run("xdotool", "getwindowpid", str(target)) == str(pid), "screen")
            current, _, _ = session["_processes"](probe.owned, probe.running())
            require(current[pid] == prior.before[pid])
            info = dict.fromkeys(tray["PASSIVE_COUNTS"], 0)
            summary = tray["_process_summary"](current, prior, len(current), info, deadline)
            info.update(tray["_descendant_observation"](current, deadline))
            result["samples"].append(dict(elapsed_ms=int((time.monotonic()-deadline+16)*1000),
                                          state="observed", processes=summary, isolation=info))
            time.sleep(1)
        steps.append("samples")
        guard()
        require(len(scan(spi, app, pid, deadline, panel=True)[2]) == 1
                and visible(run, pid) == ids and run("xdotool", "getactivewindow") == str(target)
                and run("xdotool", "getwindowpid", str(target)) == str(pid), "changed")
        run("wmctrl", "-ic", hex(target))
        time.sleep(.7)
        guard()
        require(visible(run, pid) == {wid} and run("xdotool", "getactivewindow") == str(wid), "cannot-return")
        result.update(state="settings-checked", renderer_verified=verified_renderer(result["samples"]), safe_return=True)
        steps.append("returned")
    except Hold as exc:
        result["state"] = str(exc) if str(exc) in STATES else "unavailable"
    except Exception:
        result["state"] = "unavailable"
    return checked(result, tray)
