"""Observe only a pre-existing, disconnected Feishu item's exact SNI exit affordance."""
import os
from pathlib import Path
import pwd
import sys
import time

from lark_scope import PRODUCT, require

ROOT = Path("/usr/local/lib/ming-qa-domestic")
LIB = Path("/usr/lib/ming-os")
MAIN = "/opt/bytedance/feishu/feishu"
ARCHIVE = "5212a8706d24c34fdf472850295a8e0d5a2f6843b46274905fbd896474bcbd46"
MAIN_DIGEST = "39820825af2af2c79f9bae94cb33d4dc3285e590725945def51ca349fdb6e3c5"
FLAGS = ("sni_readonly", "sni_shell_watcher", "sni_package_registered", "sni_window_owner",
         "sni_unique_owner", "sni_exact_quit", "sni_stable_quit", "sni_no_exact_quit",
         "sni_changed", "sni_unavailable")


def owner_stamp(pid):
    root = Path("/proc") / str(pid)
    fields = (root / "stat").read_bytes().rsplit(b") ", 1)[1].split()
    uid = str(os.getuid())
    ids = [s.split()[1:] for s in (root / "status").read_text().splitlines() if s.startswith("Uid:")]
    require(ids == [[uid]*4] and root.stat().st_uid == os.getuid() and fields[0] not in (b"Z", b"X")
            and (root / "exe").samefile(MAIN) and os.readlink(root / "exe") == MAIN, "launch-identity")
    return fields[19]


def observed(registry, owners, pid, live, flags):
    """Reuse the read-only Registry methods. No action, GTK traversal, or window input."""
    first = None
    for _ in range(2):
        members = live()
        shell, ids = registry.watcher()
        flags["sni_shell_watcher"] = True
        owned, count = owners(ids, lambda name: registry.resolve(name)[1], members)
        flags["sni_package_registered"] = bool(owned)
        flags["sni_window_owner"] = pid in owned
        if owned != {pid} or count != 1:
            return
        flags["sni_unique_owner"] = True
        snapshot = registry.snapshot(pid)
        require(snapshot[:2] == (shell, ids) and snapshot[4].kind == "quit")
        flags["sni_exact_quit"] = True
        if first is not None:
            live()
            flags["sni_stable_quit"] = snapshot == first
            flags["sni_changed"] = snapshot != first
            return first if snapshot == first else None
        first = snapshot
        time.sleep(.3)


def observe(base, pid, stamp, session, witness=None):
    uid = os.getuid()
    plan = base.plan
    dmi = Path("/sys/class/dmi/id")
    require(__debug__ and sys.flags.isolated and sys.platform == "linux" and uid == os.geteuid()
            and 1000 <= uid < 60000 and pwd.getpwuid(uid).pw_name == "mingtester"
            and Path(__file__) == ROOT / "feishu_tray.py" and Path(__file__).resolve() == Path(__file__)
            and (dmi / "sys_vendor").read_text().strip() == "QEMU"
            and (dmi / "product_name").read_text().strip() == PRODUCT
            and base.phase in ("first", "reopen") and (dmi / "product_version").read_text().strip() == base.phase
            and plan["app"] == "feishu" and plan["new"]["sha256"] == ARCHIVE
            and plan["new"]["payload"]["main"]["sha256"] == MAIN_DIGEST
            and base.data["window_elf"] and base.data["window_closed"] and base.data["close_remaining"] > 0
            and base.data["renderer_restricted"] and not base.data["sandbox_disabled"], "launch-identity")
    from tray_action import Registry, Stop
    from session_probe import _tray_owners

    def live():
        require(set(os.listdir("/sys/class/net")) == {"lo"} and not base.owner["session"](session)[1]
                and not base.owner["focused_agent"]() and owner_stamp(pid) == stamp, "launch-identity")
        members = base.check["vendor_processes"]("feishu")
        require(members.get(pid) == MAIN and len(members) == base.data["close_remaining"], "launch-identity")
        return members

    flags = dict.fromkeys(FLAGS, False)
    registry = None
    try:
        live()
        for file in (Path(MAIN), Path("/usr/bin/ming-shell"), LIB / "ming_shell/__init__.py",
                     LIB / "ming_shell/tray27.py", LIB / "ming_shell/tray27_bus.py"):
            require(file.is_file() and file.resolve() == file and file.stat().st_uid == 0
                    and not file.stat().st_mode & 0o022, "launch-identity")
        require(base.digest(Path(MAIN)) == MAIN_DIGEST, "launch-identity")
        sys.path.insert(0, str(LIB))
        try:
            from ming_shell import tray27, tray27_bus
            require(Path(tray27.__file__) == LIB / "ming_shell/tray27.py"
                    and Path(tray27_bus.__file__) == LIB / "ming_shell/tray27_bus.py", "launch-identity")
        finally:
            sys.path.pop(0)
        registry = Registry(tray27, tray27_bus, time.monotonic() + 4)
        flags["sni_readonly"] = True
        sample = observed(registry, _tray_owners, pid, live, flags)
        # The optional pointer is session-local only. No bus, menu, process
        # or item identifiers enter the structured result or the serial wire.
        if witness is not None and sample is not None:
            witness.append(sample)
    except Stop as exc:
        flags["sni_no_exact_quit"] = exc.args == ("no-quit",)
        flags["sni_unavailable"] = not flags["sni_no_exact_quit"]
    except Exception:
        flags["sni_unavailable"] = True
    finally:
        if registry is not None:
            try:
                registry.bus.close_sync(None)
            except Exception:
                flags["sni_unavailable"] = True
    return flags


def confirmed(data):
    return (data.get("close_remaining", 0) > 0 and data.get("window_closed") is True
            and data.get("exited_after_close") is False and data.get("renderer_restricted") is True
            and all(data.get(k) is True for k in FLAGS[:7])
            and all(data.get(k) is False for k in FLAGS[7:]))
