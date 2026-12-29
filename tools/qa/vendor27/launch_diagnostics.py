"""Offline first-window observations. Never use secondary signals as acceptance."""
import os
from pathlib import Path
import re
import shutil


TARGETS = {"xmind", "utools", "workbuddy"}
FLAGS = ("entry_owned", "entry_visible", "exec_owned", "entry_disables_sandbox", "entry_background")
COUNTS = ("owned_processes", "entry_processes", "managed", "mapped", "undersized", "max_width",
          "max_height", "descendants_without_exe", "renderer_count", "flattened", "unreadable",
          "filtered", "no_new_privs", "disabled", "renderer_comm", "zygote", "gpu", "utility",
          "other", "process_sandbox_off", "helper_present", "helper_setuid_root")
OFF = {b"--no-sandbox", b"--disable-seccomp-filter-sandbox", b"--disable-setuid-sandbox"}


def unsafe_flags(command):
    return any(token in command for token in OFF)


def desktop_entry(gio, desktop, owned):
    path = Path("/usr/share/applications") / desktop
    info = gio.DesktopAppInfo.new_from_filename(str(path))
    exe = shutil.which(info.get_executable()) if info else None
    target = str(Path(exe).resolve()) if exe else ""
    args = set((info.get_commandline() or "").encode().split()) if info else set()
    return dict(entry_owned=str(path) in owned and path.resolve() == path and path.stat().st_uid == 0
                and not (Path("/usr/local/share/applications") / desktop).exists(),
                entry_visible=bool(info and info.should_show()), exec_owned=target in owned,
                entry_disables_sandbox=unsafe_flags((info.get_commandline() or "").encode()) if info else False,
                entry_background=bool({b"--hidden", b"--background", b"--start-hidden"} & args)), target


def process_observations(processes, owned, target, renderer):
    diag = renderer(processes, details=True)
    row = dict(diag["process_diagnostics"], renderer_count=diag["renderer_count"],
               owned_processes=len(processes), entry_processes=sum(path == target for path in processes.values()),
               descendants_without_exe=0, process_sandbox_off=0, helper_present=0, helper_setuid_root=0)
    for name in owned:
        if name.endswith("/chrome-sandbox"):
            try:
                st = Path(name).stat()
                row["helper_present"] += 1
                row["helper_setuid_root"] += int(st.st_uid == 0 and bool(st.st_mode & 0o4000))
            except OSError:
                pass
    for pid in processes:
        try:
            args = set(re.split(rb"[\x00 \t]+", (Path("/proc") / str(pid) / "cmdline").read_bytes()))
            row["process_sandbox_off"] += int(bool(args & OFF))
            # Some sandboxed children do not expose /proc/<pid>/exe to the user.
            # Count them separately. They cannot prove a renderer belongs to the package.
            children = (Path(f"/proc/{pid}/task/{pid}/children")).read_text().split()
            for child in children[:128]:
                try:
                    os.readlink(f"/proc/{child}/exe")
                except PermissionError:
                    row["descendants_without_exe"] += 1
                except OSError:
                    pass
        except OSError:
            pass
    return row


def window_observations(processes, run):
    row = dict(managed=0, mapped=0, undersized=0, max_width=0, max_height=0)
    if not processes:
        return row
    clients = re.findall(r"0x[0-9a-fA-F]+", run("xprop", "-root", "_NET_CLIENT_LIST"))[:48]
    for wid in clients:
        pid = run("xdotool", "getwindowpid", wid, allowed=(0, 1))
        if not pid.isdigit() or int(pid) not in processes:
            continue
        row["managed"] += 1
        visible = run("xdotool", "search", "--onlyvisible", "--pid", pid, allowed=(0, 1)).splitlines()
        if str(int(wid, 16)) not in visible:
            continue
        row["mapped"] += 1
        size = dict(re.findall(r"^(WIDTH|HEIGHT)=(\d+)$",
                               run("xdotool", "getwindowgeometry", "--shell", wid, allowed=(0, 1)), re.M))
        w, h = int(size.get("WIDTH", 0)), int(size.get("HEIGHT", 0))
        row["max_width"] = max(row["max_width"], w)
        row["max_height"] = max(row["max_height"], h)
        row["undersized"] += int(w < 180 or h < 100)
    return row


def verified(rows):
    if type(rows) is not list or not 1 <= len(rows) <= 16:
        raise ValueError("sample limit")
    for row in rows:
        if (type(row) is not dict or set(row) != set(FLAGS + COUNTS + ("phase", "elapsed_ms"))
                or row["phase"] not in ("offline", "closed")
                or type(row["elapsed_ms"]) is not int or not 0 <= row["elapsed_ms"] <= 90000
                or any(type(row[k]) is not bool for k in FLAGS)
                or any(type(row[k]) is not int or not 0 <= row[k] <= (32768 if k.startswith("max_") else 1024)
                       for k in COUNTS)
                or not row["undersized"] <= row["mapped"] <= row["managed"]
                or not row["renderer_count"] <= row["owned_processes"]
                or any(row[k] > row["renderer_count"] for k in ("no_new_privs", "filtered", "disabled"))):
            raise ValueError("invalid launch sample")
    return rows
