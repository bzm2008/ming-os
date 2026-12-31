"""Read-only memory census inside a fresh, offline, disposable installed VM."""
import json
import os
from pathlib import Path
import pwd
import re
import select
import socket
import struct
import sys
from time import monotonic

sys.path.insert(0, str(Path(__file__).resolve().parent))
from contract import (BROWSER_ROLES, CPU_KEYS, EVENTS, GROUP_KEYS, GROUPS, MEM_KEYS, OUT, ROOT,
                      SHELL_VMA_KEYS, VMSTAT, WIRE, check)


def now_ms():
    return round(monotonic() * 1000)


def guard(sha):
    dmi = Path("/sys/class/dmi/id")
    build = json.loads(Path("/etc/ming-os-build.json").read_bytes())
    check(sys.platform == "linux" and sys.flags.isolated and os.geteuid() == 0
          and Path(__file__) == ROOT / "sampler.py" and Path(__file__).stat().st_uid == 0
          and not Path(__file__).stat().st_mode & 0o022
          and (dmi / "sys_vendor").read_text().strip() == "QEMU"
          and (dmi / "product_name").read_text().strip() == "MingQAApps"
          and socket.if_nameindex() == [(1, "lo")]
          and not Path("/run/live/medium").exists()
          and Path("/etc/ming-ota-slot").read_text().strip() == "A"
          and build["source_commit"] == sha and build["architecture"] == "amd64")
    check(OUT.resolve(strict=True) == OUT and OUT.stat().st_uid == 0 and not OUT.stat().st_mode & 0o077)


def fields(text):
    return {key: int(value.split()[0]) for key, value in (line.split(":", 1)
            for line in text.splitlines() if ":" in line) if value.strip().split() and value.split()[0].isdecimal()}


def category(args, uid, owner_uid=1000):
    # Command lines stay in the guest. Only predetermined category labels are returned.
    names = {Path(token).name for token in args}
    first = Path(args[0]).name
    if any(str(ROOT) in token for token in args):
        return "qa"
    if "workbench" in args and "-m" in args or "papyrus-workbench" in names:
        return "papyrus"
    if names & {"soffice", "soffice.bin", "libreoffice"}:
        return "libreoffice"
    if "/usr/share/ming-music" in args:
        return "music"
    if "/usr/lib/ming-tea/app-chat" in args or any(
            entry.startswith("--app-path=") and entry.split("=", 1)[1] == "/usr/lib/ming-tea/app-chat"
            for entry in args):
        return "tea"
    if first in ("firefox", "firefox-esr") or "ming-browser" in args:
        return "browser"
    matches = {
        "ming-shell": ("ming-shell", "ming-shell.py", "ming_shell"),
        "ming-wm": ("ming-wm",), "ming-session": ("ming-session",),
        "ming-power": ("ming-powerd", "ming-powerd.py"),
        "ming-update": ("ming-updated", "ming-updated.py", "ming-update-check"),
        "ming-agent": ("ming-agent", "ming-agent-service", "ming-agent.py"),
        "ming-settings": ("ming-settings", "ming-settings.py"),
        "ming-search": ("ming-search", "ming-search.py"),
        "ming-store": ("ming-store", "ming-store.py"),
        "ming-files": ("ming-files", "ming-files.py"),
        "ming-recorder": ("ming-recorder",),
        "fcitx5": ("fcitx5", "fcitx5-dbus-watcher"),
        "pipewire": ("pipewire", "pipewire-pulse"),
        "wireplumber": ("wireplumber",),
        "x11": ("Xorg", "Xwayland"),
        "lightdm": ("lightdm", "ming-lightdm-greeter", "login27.py"),
        "polkit": ("polkitd", "lxpolkit"),
        "systemd": ("systemd", "systemd-journald", "systemd-logind", "systemd-udevd",
                    "systemd-userwork", "systemd-timesyncd", "systemd-resolved"),
        "dbus": ("dbus-daemon", "dbus-broker", "dbus-broker-launch"),
        "network": ("NetworkManager", "wpa_supplicant"),
        "gvfs": ("gvfsd", "gvfsd-fuse", "gvfsd-trash", "gvfsd-metadata", "gvfs-udisks2-volume-monitor",
                 "gvfs-afc-volume-monitor", "gvfs-goa-volume-monitor", "gvfs-gphoto2-volume-monitor",
                 "gvfs-mtp-volume-monitor", "gvfsd-network", "gvfsd-dnssd", "gvfsd-recent", "gvfsd-http"),
        "at-spi": ("at-spi-bus-launcher", "at-spi2-registryd"),
        "dconf": ("dconf-service",),
        "keyring": ("gnome-keyring-daemon", "gcr-ssh-agent", "gcr-prompter", "gcr-ssh-agent-standalone"),
        "ming-notify": ("ming-notify", "ming-notify.py", "ming-notificationd", "ming-notifications.py"),
        "ming-account": ("ming-account", "ming-account.py", "ming-account-control"),
        "ming-ai": ("ming-ai", "ming_sca.py"),
        "ming-sentinel": ("ming-sentinel",),
        "ming-browser-host": ("ming-browser-host", "ming-browserctl"),
        "ming-app-drawer": ("ming-app-drawer", "ming-app-drawer.py"),
        "ming-oobe": ("ming-oobe", "ming-oobe.py"),
        "ming-developer": ("ming-developer-broker",),
        "ming-clipboard": ("ming-clipboard", "ming-clipboard.py", "ming-clipboardd"),
        "ming-ime": ("ming-ime", "ming-ime-upgrade", "ming-ime.py"),
        "ming-lock": ("ming-lock", "ming-lock.py"),
        "desktop-helpers": ("xdg-user-dirs-update", "xdg-desktop-portal-xapp", "xdg-desktop-menu",
                            "xdg-open", "gio-launch-desktop", "xdg-user-dirs-gtk-update", "tumblerd",
                            "im-launch", "xsettingsd", "xinit"),
        "udisks": ("udisksd",),
        "printing": ("cupsd", "cups-browsed"),
        "bluetooth": ("bluetoothd", "obexd"),
        "upower": ("upowerd",),
        "portal": ("xdg-desktop-portal", "xdg-desktop-portal-gtk", "xdg-permission-store",
                   "xdg-document-portal"),
    }
    if first in ("dbus-daemon", "dbus-broker", "dbus-broker-launch") and uid == owner_uid:
        return "session-dbus"
    for name, known in matches.items():
        if names.intersection(known):
            return name
    return "other-user" if uid == owner_uid else "other-service"


# Linux's task name is limited to 15 bytes. Accept only fixed Gecko names
# corresponding to known runtime roles. A child with an unrecognized task
# name remains an unknown browser child rather than being called preallocated.
GECKO_NAMES = {
    "Prealloc Process"[:15]: "preallocated", "Web Content": "web",
    "Isolated Web Content"[:15]: "isolated-web", "Privileged Content"[:15]: "privileged-web",
    "WebExtensions": "extension", "Socket Process": "socket", "GPU Process": "gpu",
    "RDD Process": "rdd", "Utility Process": "utility",
}


def browser_role(comm, child):
    return GECKO_NAMES.get(comm, "other-child" if child else "parent")


def shell_private_vmas(text):
    """Count private pages by VMA backing, without storing any mapped name/path."""
    result = dict.fromkeys(SHELL_VMA_KEYS[2:], 0)
    backing = None
    header = re.compile(r"^[0-9a-f]+-[0-9a-f]+\s+\S+\s+\S+\s+\S+\s+(\d+)(?:\s+(.+))?$")
    for line in text.splitlines():
        opened = header.fullmatch(line)
        if opened:
            inode, name = opened.groups()
            if int(inode):
                backing = "inode_vma_private_kib"
            elif not name or name in ("[heap]", "[stack]") or name.startswith(("[anon:", "[anon_shmem:")):
                backing = "anonymous_vma_private_kib"
            else:
                backing = "special_vma_private_kib"
        elif line.startswith(("Private_Dirty:", "Private_Clean:")):
            check(backing is not None, "missing VMA header")
            result[backing] += int(line.split()[1])
    check(backing is not None, "no VMA headers")
    return result


def rollup(path):
    data = fields(path.read_text())
    pss, rss = data["Pss"], data["Rss"]
    uss = data["Private_Clean"] + data["Private_Dirty"]
    check(uss <= pss <= rss, "inconsistent rollup")
    result = dict.fromkeys(GROUP_KEYS, 0)
    result.update(readable=1, pss_kib=pss, uss_kib=uss, rss_kib=rss, swap_pss_kib=data.get("SwapPss", 0),
                  private_clean_kib=data["Private_Clean"], private_dirty_kib=data["Private_Dirty"])
    if all(key in data for key in ("Pss_Anon", "Pss_File", "Pss_Shmem")):
        result.update(split_readable=1, pss_anon_kib=data["Pss_Anon"],
                      pss_file_kib=data["Pss_File"], pss_shmem_kib=data["Pss_Shmem"])
    return result


def process_census(proc=Path("/proc"), owner_uid=1000):
    groups = {}
    browser_roles = {}
    shell_vma = dict.fromkeys(SHELL_VMA_KEYS, 0)
    processes = {}
    unreadable = no_address_space = raced = 0
    for directory in proc.iterdir():
        if not directory.name.isdecimal():
            continue
        try:
            status = (directory / "status").read_text()
            vals = fields(status)
            args = (directory / "cmdline").read_bytes().decode(errors="replace").rstrip("\0").split("\0")
            if args == [""] or "VmRSS" not in vals:
                no_address_space += 1
                continue
            group = category(args, vals["Uid"], owner_uid)
            check(group in GROUPS)
            comm = next(line.split(":", 1)[1].strip() for line in status.splitlines() if line.startswith("Name:"))
            processes[int(directory.name)] = (directory, vals["PPid"], group, comm, "-contentproc" in args)
        except (OSError, KeyError, ValueError, StopIteration):
            raced += 1
    # Browser/Electron descendants may have only a worker command line.
    for directory, parent, group, comm, contentproc in processes.values():
        child = contentproc
        if group in ("other-user", "other-service", "browser"):
            for _ in range(16):
                ancestor = processes.get(parent)
                if not ancestor:
                    break
                parent = ancestor[1]
                if ancestor[2] in ("browser", "music", "tea", "papyrus", "libreoffice", "qa"):
                    if group == "browser" and ancestor[2] != "browser":
                        break
                    group = ancestor[2]
                    child = True
                    break
        observed = dict.fromkeys(GROUP_KEYS, 0)
        try:
            observed = rollup(directory / "smaps_rollup")
        except (OSError, KeyError, ValueError):
            unreadable += 1
        observed["processes"] = 1
        target = groups.setdefault(group, dict.fromkeys(GROUP_KEYS, 0))
        for key, value in observed.items():
            target[key] += value
        if group == "browser":
            role = browser_role(comm, child)
            check(role in BROWSER_ROLES)
            target = browser_roles.setdefault(role, dict.fromkeys(GROUP_KEYS, 0))
            for key, value in observed.items():
                target[key] += value
        elif group == "ming-shell":
            try:
                details = shell_private_vmas((directory / "smaps").read_text())
                shell_vma["readable"] += 1
                for key, value in details.items():
                    shell_vma[key] += value
            except (OSError, ValueError):
                shell_vma["unreadable"] += 1
    return groups, unreadable, no_address_space, raced, browser_roles, shell_vma


def collect(phase):
    start = now_ms()
    mem = fields(Path("/proc/meminfo").read_text())
    optional = {"SecPageTables", "Percpu"}
    values = {key: mem.get(key, 0) if key in optional else mem[key] for key in MEM_KEYS}
    groups, unreadable, no_address_space, raced, roles, shell_vma = process_census(
        owner_uid=pwd.getpwnam("mingtester").pw_uid)
    psi = {}
    for line in Path("/proc/pressure/memory").read_text().splitlines():
        key, *fields_ = line.split()
        psi[key] = int(next(value[6:] for value in fields_ if value.startswith("total=")))
    vmstat = dict(line.split() for line in Path("/proc/vmstat").read_text().splitlines())
    cpu = [int(x) for x in Path("/proc/stat").read_text().splitlines()[0].split()[1:9]]
    ticks = dict(zip(CPU_KEYS, (sum(cpu[:3]) + sum(cpu[5:]), sum(cpu))))
    return dict(t_ms=start, sample_ms=now_ms()-start, phase=phase, mem_kib=values, groups=groups,
                unreadable=unreadable, no_address_space=no_address_space, raced=raced, psi_total_us=psi,
                browser_roles=roles, shell_vma=shell_vma,
                vmstat={key: int(vmstat[key]) for key in VMSTAT}, cpu=ticks)


def run(sha):
    guard(sha)
    os.umask(0o077)
    uid = pwd.getpwnam("mingtester").pw_uid
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as channel:
        channel.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
        channel.bind(WIRE)
        os.chmod(WIRE, 0o666)
        # The service directory is root-owned, and SO_PASSCRED verifies the synthetic user's UID.
        phase = "boot"
        deadline = monotonic() + 650
        with (OUT / "samples.jsonl").open("x") as stream:
            interval = 2.0
            due = monotonic()
            while monotonic() < deadline:
                if not select.select([channel], [], [], max(0, due-monotonic()))[0]:
                    row = collect(phase)
                    stream.write(json.dumps(row, separators=(",", ":")) + "\n")
                    stream.flush()
                    due = max(due + interval, monotonic() + .3)
                    continue
                raw, metadata, flags, _ = channel.recvmsg(32, socket.CMSG_SPACE(12))
                check(not flags and len(metadata) == 1)
                level, kind, payload = metadata[0]
                pid, caller, _ = struct.unpack("iII", payload)
                check(level == socket.SOL_SOCKET and kind == socket.SCM_CREDENTIALS and caller == uid
                      and pid > 1, "unexpected sampler sender")
                event = raw.decode("ascii")
                if event == "failed":
                    return False
                check(event == EVENTS[0 if phase == "boot" else EVENTS.index(phase)+1], "phase order")
                if event == "done":
                    return True
                phase = event
                due = monotonic()
    return False


if __name__ == "__main__":
    try:
        passed = run(sys.argv[1])
    except Exception:
        passed = False
    print("MING_MEMORY2701_DONE!" if passed else "MING_MEMORY2701_FAILED!", flush=True)
    raise SystemExit(0 if passed else 1)
