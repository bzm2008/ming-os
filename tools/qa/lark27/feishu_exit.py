"""Explicit single-image QA. Read SNI state, press only the verified Shell's GTK controls once."""
import os
from pathlib import Path
import pwd
import re
import sys
import time

import feishu_tray as tray
from lark_scope import GUI_EXIT, GUI_IMAGE, OBSERVE, PRODUCT, require

BUILD = "2700-release-84ad76c9fafe-20261230T082013Z"
PRIOR = "52667752692"
PACKAGE = "bytedance-feishu-stable"
DESKTOP = "bytedance-feishu.desktop"
ENTRY = "/usr/bin/bytedance-feishu-stable"
DESKTOP_SHA = "3709ceb0f70377791deba99c3279dcbde1282ab7f2c0f8567b9442578e8cd0da"
TOOLS = {"tray_action.py": "0ceba3a9b9417db433b6c324ae66fa2b5a28dd3bef13d65057d565de90a628a2",
         "session_probe.py": "619a4cfa2851feb01db4900a75429a3dccab23de20e170c2e9c4f95deef2a268"}
STEPS = ("verified", "center", "expanded", "menu", "quit")
FLAGS = tuple("tray_gui_" + key for key in STEPS) + (
    "tray_gui_requested", "tray_gui_registry_clear", "tray_gui_processes_gone", "tray_gui_success",
    "tray_gui_changed", "tray_gui_ambiguous", "tray_gui_abnormal", "tray_gui_unavailable",
    "tray_gui_owner_nonzero", "tray_gui_owner_signal", "tray_gui_child_nonzero", "tray_gui_child_signal",
    "tray_gui_exit_not_attributed")
COUNTS = ("tray_gui_remaining", "tray_gui_quiet_ms", "tray_gui_clean_samples")


def scope(plan, build):
    new = plan["new"]
    payload = new["payload"]
    require(plan.get(GUI_EXIT) is True and OBSERVE not in plan and plan["app"] == "feishu"
            and build == BUILD and plan["gui_image"] == GUI_IMAGE and plan["commit"] == GUI_IMAGE.split()[1]
            and plan["gui_prior"] == PRIOR and plan["mode"] == "fresh" and not plan["legacy"]
            and plan["old"] == new and plan["package"] == PACKAGE and plan["desktop"] == DESKTOP
            and plan["command"] == ENTRY + " %U" and plan["executable"] == ENTRY
            and new["version"] == "8.4.23-0" and new["sha256"] == tray.ARCHIVE and new["size"] == 434777920
            and payload["deployment_plugin"] is None and payload["main"]["path"] == tray.MAIN
            and payload["main"]["sha256"] == tray.MAIN_DIGEST and payload["desktop"]["sha256"] == DESKTOP_SHA
            and payload["desktop"]["path"] == "/usr/share/applications/" + DESKTOP
            and payload["program"]["path"] == "/opt/bytedance/feishu/bytedance-feishu"
            and payload["program"]["wrapper"] is True and payload["program"]["unsafe"] is False, "tray-scope")


def permitted(item, choice, stats):
    # Intersect the installed Shell's choice with a closed Feishu-only label
    # vocabulary. Never infer "quit" from a substring or a window title.
    if not (choice.kind == "quit" and type(choice.node) is int and choice.node > 0
            and type(choice.revision) is int and choice.revision >= 0 and type(choice.label) is str
            and choice.label.isprintable() and len(choice.label) <= 96 and item.menu and item.name
            and stats.get("state") == "eligible" and stats.get("eligible") == stats.get("recognized") == 1
            and stats.get("malformed") == 0):
        return False
    label = re.sub(r"^_(?=[a-zA-Z])| *\([&_]?[qQxXoO]\)$", "", choice.label).strip().lower()
    if label in ("退出", "退出程序", "退出应用", "exit", "quit"):
        return True
    brand = item.name.strip().lower()
    return brand in ("飞书", "feishu") and label in ("退出" + brand, "退出 " + brand, "quit " + brand, "exit " + brand)


def verify(registry, owners, pid, members, expected):
    shell, ids = registry.watcher()
    require((shell, ids) == expected[:2] and owners(ids, lambda key: registry.resolve(key)[1], members)
            == ({pid}, 1), "tray-changed")
    live = registry.snapshot(pid)
    require(live == expected and permitted(live[3], live[4], registry.menu_stats), "tray-changed")


def ready(data):
    return (tray.confirmed(data) and data.get("window_elf") is True and data.get("window_stable") is True
            and data.get("entry_verified") is True and data.get("single_visible_entry") is True
            and data.get("alias_verified") is True and data.get("helper_modes") == 0
            and data.get("renderer_count", 0) > 0 and data.get("renderer_count") == data.get("filtered")
            == data.get("no_new_privs") and data.get("renderer_unreadable") == data.get("descendants_without_exe")
            == data.get("descendants_unreadable") == 0 and data.get("sandbox_disabled") is False
            and data.get("descendant_unsafe") is False)


def evidence(data):
    return (ready(data) and all(data.get(k) is True for k in FLAGS[:9])
            and all(data.get(k) is False for k in FLAGS[9:]) and data.get("tray_gui_remaining") == 0
            and 3 <= data.get("tray_gui_clean_samples", -1) <= 32
            and 2000 <= data.get("tray_gui_quiet_ms", -1) <= 12000)


def classify_abnormal(read, tracked, owner):
    """A second read may miss a reaped child. Never infer a successful exit."""
    observed = {}
    for process, original in tuple(tracked.items())[:511]:
        if type(process) is not int or process <= 1 or type(original) is not int:
            continue
        try:
            start, state, code = read(process)
        except (OSError, ValueError, IndexError):
            continue
        if start != original or state != b"Z" or type(code) is not int or not 0 < code <= 65535:
            continue
        role = "owner" if process == owner else "child"
        if os.WIFEXITED(code) and os.WEXITSTATUS(code):
            observed["tray_gui_" + role + "_nonzero"] = True
        elif os.WIFSIGNALED(code):
            observed["tray_gui_" + role + "_signal"] = True
    return observed or {"tray_gui_exit_not_attributed": True}


def submit(action, snapshot, validate, sample, deadline, result):
    validate()
    result["steps"].append("verified")
    # Existing Shell-only AT-SPI navigation calls validate before *each*
    # single action. No arbitrary menu activation or fallback path.
    action._navigate(snapshot, result, validate, deadline)
    require(tuple(result["steps"]) == STEPS and time.monotonic() < deadline, "tray-changed")
    result["result"] = action._observe(result, sample, min(deadline, time.monotonic() + 11))


def run(base, pid, stamp, session, owned, witness):
    from gi.repository import Gio
    from ming_shell import tray27, tray27_bus
    import tray_action as action
    from session_probe import _tray_owners
    data = base.data
    scope(base.plan, BUILD)
    uid = os.getuid()
    dmi = Path("/sys/class/dmi/id")
    require(__debug__ and sys.flags.isolated and sys.platform == "linux" and 1000 <= uid < 60000
            and uid == os.geteuid() and pwd.getpwuid(uid).pw_name == "mingtester"
            and Path(__file__) == tray.ROOT / "feishu_exit.py" and Path(__file__).resolve() == Path(__file__)
            and not Path("/run/live").exists() and Path("/etc/ming-ota-slot").read_text().strip() == "A"
            and (dmi / "sys_vendor").read_text().strip() == "QEMU"
            and (dmi / "product_name").read_text().strip() == PRODUCT and base.phase in ("first", "reopen")
            and (dmi / "product_version").read_text().strip() == base.phase and ready(data)
            and len(witness) == 1 and not any(k in data for k in FLAGS + COUNTS)
            and tuple(action.STEPS) == STEPS and Gio is base.Gio, "tray-scope")
    for name, digest in TOOLS.items():
        path = tray.ROOT / name
        require(Path(sys.modules[path.stem].__file__) == path == path.resolve() and path.stat().st_uid == 0
                and not path.stat().st_mode & 0o022 and base.digest(path) == digest, "tray-scope")
    require(base.check["package_state"](PACKAGE) == dict(installed=True, version="8.4.23-0", architecture="amd64")
            and owned == set(base.check["run"]("dpkg-query", "-L", PACKAGE).splitlines()) and tray.MAIN in owned
            and base.digest(Path(tray.MAIN)) == tray.MAIN_DIGEST
            and base.digest(Path("/usr/share/applications") / DESKTOP) == DESKTOP_SHA, "tray-scope")
    result = dict(result="unavailable", steps=[], registry_clear=False, remaining=None, clean_samples=0, quiet_ms=0)
    flags = dict.fromkeys(FLAGS, False)
    flags["tray_gui_requested"] = True
    registry = None
    tracked = {}
    snapshot, = witness

    def isolated():
        require(set(os.listdir("/sys/class/net")) == {"lo"} and not base.owner["session"](session)[1]
                and not base.owner["focused_agent"](), "tray-changed")

    def validate():
        isolated()
        require(tray.owner_stamp(pid) == stamp and not base.driver["window"]("feishu", owned), "tray-changed")
        members = base.check["vendor_processes"]("feishu")
        require(members.get(pid) == tray.MAIN and len(members) == data["close_remaining"]
                and all(exe in owned for exe in members.values()), "tray-changed")
        action._tree(tracked, members)
        verify(registry, _tray_owners, pid, members, snapshot)
        require(tray.owner_stamp(pid) == stamp, "tray-changed")
        isolated()

    def sample():
        isolated()
        current = base.check["vendor_processes"]("feishu")
        remaining = action._tree(tracked, current)
        clear = registry.cleared(snapshot)
        return max(len(current), remaining), clear

    try:
        isolated()
        deadline = time.monotonic() + 22
        registry = action.Registry(tray27, tray27_bus, deadline)
        submit(action, snapshot, validate, sample, deadline, result)
    except (RuntimeError, action.Stop) as error:
        reason = error.args[0] if error.args else "unavailable"
        if reason == "abnormal":
            flags.update(classify_abnormal(action._proc, tracked, pid))
        result["result"] = reason if reason in ("changed", "abnormal", "ambiguous", "tray-changed") else "unavailable"
    except Exception:
        result["result"] = "unavailable"
    finally:
        if registry is not None:
            try:
                registry.bus.close_sync(None)
            except Exception:
                result["result"] = "unavailable"
    require(result["steps"] == list(STEPS[:len(result["steps"])]), "tray-changed")
    for name in result["steps"]:
        flags["tray_gui_" + name] = True
    flags["tray_gui_changed"] = result["result"] in ("changed", "tray-changed")
    flags["tray_gui_ambiguous"] = result["result"] == "ambiguous"
    flags["tray_gui_abnormal"] = result["result"] == "abnormal"
    flags["tray_gui_unavailable"] = result["result"] == "unavailable"
    flags["tray_gui_registry_clear"] = result["registry_clear"] is True
    flags["tray_gui_processes_gone"] = result["remaining"] == 0
    flags["tray_gui_success"] = result["result"] == action.SUCCESS
    data.update(flags)
    if result["remaining"] is not None:
        data.update(tray_gui_remaining=result["remaining"], tray_gui_quiet_ms=result["quiet_ms"],
                    tray_gui_clean_samples=result["clean_samples"])
    require(evidence(data), "tray-exit")
