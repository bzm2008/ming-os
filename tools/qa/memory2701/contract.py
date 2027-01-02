"""Shared benchmark protocol. All exported process categories are fixed labels."""
import json
import math
from pathlib import Path
import re
import stat

BASE = ("52780378400", "aea70b2b6331f1e987dbbbea2c61446636e960e2",
        "174185e33d284719b9a2bc6b987758f1a06419c4bee7518f564769b6436a9da4", 1860247552)
ROOT = Path("/usr/local/lib/ming-qa-memory2701")
OUT = Path("/var/lib/ming-qa-memory2701")
HOME = Path("/home/mingtester")
USER_REPORT = HOME / ".cache/ming-qa-memory2701.json"
WIRE = "/run/ming-qa-memory2701/sampler"
PHASES = ("boot", "warmup", "idle", "launch", "switch", "cooldown", "reopen", "recovery")
EVENTS = PHASES[1:] + ("done",)
APPS = ("browser", "papyrus")
PRELAUNCH = "dom.ipc.processPrelaunch.enabled"
POLICY_PATHS = ("/etc/firefox-esr/policies/policies.json", "/usr/lib/firefox-esr/distribution/policies.json")
DEBIAN_POLICY_ALIAS = "/usr/share/firefox-esr/distribution/policies.json"
PRELAUNCH_TRIALS = ("prelaunch-01", "prelaunch-02")
BROWSER_ROLES = ("parent", "preallocated", "web", "isolated-web", "privileged-web",
                 "extension", "socket", "gpu", "rdd", "utility", "other-child")
SHELL_VMA_KEYS = ("readable", "unreadable", "anonymous_vma_private_kib", "inode_vma_private_kib",
                  "special_vma_private_kib")
GROUPS = ("qa", "ming-shell", "ming-wm", "ming-session", "ming-power", "ming-update",
          "ming-agent", "ming-settings", "ming-search", "ming-store", "ming-files",
          "ming-recorder", "browser", "papyrus", "libreoffice", "music", "tea",
          "fcitx5", "pipewire", "wireplumber", "x11", "lightdm", "polkit",
          "systemd", "dbus", "network", "portal", "gvfs", "at-spi", "dconf", "keyring",
          "ming-notify", "ming-account", "ming-ai", "ming-sentinel", "ming-browser-host",
          "ming-app-drawer", "ming-oobe", "ming-developer", "ming-clipboard", "ming-ime", "ming-lock",
          "desktop-helpers", "session-dbus", "udisks", "printing", "bluetooth", "upower",
          "other-user", "other-service")
MEM_KEYS = ("MemTotal", "MemAvailable", "MemFree", "Buffers", "Cached", "SReclaimable",
            "SUnreclaim", "Slab", "AnonPages", "Mapped", "Shmem", "KernelStack",
            "PageTables", "SecPageTables", "Percpu", "SwapTotal", "SwapFree", "Dirty",
            "Writeback", "Unevictable")
GROUP_KEYS = ("processes", "readable", "pss_kib", "uss_kib", "rss_kib", "swap_pss_kib",
              "private_clean_kib", "private_dirty_kib", "split_readable",
              "pss_anon_kib", "pss_file_kib", "pss_shmem_kib")
ROW_KEYS = {"t_ms", "sample_ms", "phase", "mem_kib", "groups", "unreadable", "no_address_space",
            "raced", "psi_total_us", "vmstat", "cpu", "browser_roles", "shell_vma"}
VMSTAT = ("pgmajfault", "pswpin", "pswpout", "oom_kill")
CPU_KEYS = ("busy_ticks", "total_ticks")


def check(condition, reason="memory QA failed"):
    if not condition:
        raise ValueError(reason)


def request(value):
    if value == "baseline\n":
        return {"baseline": BASE}
    if value in tuple(name + "\n" for name in PRELAUNCH_TRIALS):
        return {"baseline": BASE, value.strip(): BASE}
    match = re.fullmatch(r"compare ([1-9][0-9]{5,15}) ([0-9a-f]{40}) ([0-9a-f]{64}) ([1-9][0-9]{8,9})\n", value)
    check(match, "request must pin an exact candidate")
    run, sha, digest, size = match.groups()
    check(run != BASE[0] and sha != BASE[1] and digest != BASE[2], "candidate must be different")
    return {"baseline": BASE, "candidate": (run, sha, digest, int(size))}


def trial_policy(raw):
    """Exactly one default Preference may change in the synthetic installed root."""
    original = json.loads(raw)
    policy = original["policies"]["Preferences"]
    check(isinstance(policy, dict) and policy.get(PRELAUNCH) in (None, {"Value": True, "Status": "default"}),
          "unexpected baseline browser preference")
    policy[PRELAUNCH] = {"Value": False, "Status": "default"}
    return (json.dumps(original, ensure_ascii=False, indent=2) + "\n").encode()


def inspect_policy(g, path, report):
    """Only a root-owned direct path or Debian's fixed ESR distribution alias is permitted."""
    report["state"] = "checking"
    report["exists"] = g.exists(path)
    check(report["exists"], "policy path missing")
    canonical = g.realpath(path)
    is_alias = path == POLICY_PATHS[1] and canonical == DEBIAN_POLICY_ALIAS
    report["resolution"] = "direct" if canonical == path else "debian-share" if is_alias else "unexpected"
    check(canonical == path or is_alias, "policy location not allowlisted")
    report["state"] = "checking-canonical"
    check(g.realpath(canonical) == canonical and not g.is_symlink(canonical), "unsafe canonical path")
    # Check each traversed parent with lstatns so an unexpected link or
    # unprivileged writer cannot substitute a path in the disposable root.
    report["state"] = "checking-canonical-parents"
    for parent in Path(canonical).parents:
        info = g.lstatns(str(parent))
        check(stat.S_ISDIR(info["st_mode"]) and info["st_uid"] == 0 and not info["st_mode"] & 0o022,
                "unsafe canonical parent")
    if is_alias:
        report["state"] = "checking-alias"
        original_dir = str(Path(path).parent)
        info = g.lstatns(original_dir)
        check(stat.S_ISLNK(info["st_mode"]) and info["st_uid"] == 0
                and g.realpath(original_dir) == str(Path(DEBIAN_POLICY_ALIAS).parent),
                "unexpected alias chain")
        report["state"] = "checking-alias-parents"
        for parent in Path(original_dir).parents:
            info = g.lstatns(str(parent))
            check(stat.S_ISDIR(info["st_mode"]) and info["st_uid"] == 0 and not info["st_mode"] & 0o022,
                    "unsafe distribution parent")
    report["state"] = "checking-file-metadata"
    info = g.lstatns(canonical)
    report["regular"] = stat.S_ISREG(info["st_mode"])
    report["root_owned"] = info["st_uid"] == 0
    report["protected"] = not bool(info["st_mode"] & 0o022)
    check(report["regular"] and report["root_owned"] and report["protected"], "unsafe policy file")
    report["state"] = "checking-size"
    size = g.filesize(canonical)
    check(0 < size <= 128 * 1024, "invalid policy size")
    raw = g.read_file(canonical)
    check(isinstance(raw, bytes) and len(raw) == size, "invalid policy read")
    report["state"] = "verified"
    return canonical, raw


def unsigned(value):
    return type(value) is int and 0 <= value < 2**53


def numeric_map(value, keys):
    return isinstance(value, dict) and set(value) == set(keys) and all(map(unsigned, value.values()))


def validate_rows(rows, memory):
    check(isinstance(rows, list) and 1 <= len(rows) <= 450, "sample count")
    previous = -1
    for row in rows:
        check(isinstance(row, dict) and set(row) == ROW_KEYS and row["phase"] in PHASES, "row fields")
        check(all(unsigned(row[key]) for key in ("t_ms", "sample_ms", "unreadable", "no_address_space", "raced"))
              and row["t_ms"] > previous and row["sample_ms"] <= 4000, "sample timestamps")
        previous = row["t_ms"]
        m = row["mem_kib"]
        minimum = (memory - 512) * 1024
        check(numeric_map(m, MEM_KEYS) and minimum <= m["MemTotal"] <= memory * 1024
              and 0 < m["MemAvailable"] <= m["MemTotal"] and m["SwapFree"] <= m["SwapTotal"],
              "memory bounds")
        check(numeric_map(row["psi_total_us"], ("some", "full"))
              and numeric_map(row["vmstat"], VMSTAT) and numeric_map(row["cpu"], CPU_KEYS),
              "pressure/cpu")
        check(row["cpu"]["busy_ticks"] <= row["cpu"]["total_ticks"], "cpu bounds")
        check(isinstance(row["groups"], dict) and set(row["groups"]) <= set(GROUPS), "group names")
        missing = 0
        for group in row["groups"].values():
            check(numeric_map(group, GROUP_KEYS) and group["readable"] <= group["processes"]
                  and group["uss_kib"] <= group["pss_kib"] <= group["rss_kib"]
                  and group["split_readable"] <= group["readable"]
                  and group["private_clean_kib"] + group["private_dirty_kib"] == group["uss_kib"], "group bounds")
            missing += group["processes"] - group["readable"]
        check(missing == row["unreadable"], "coverage accounting")
        roles = row["browser_roles"]
        check(isinstance(roles, dict) and set(roles) <= set(BROWSER_ROLES)
              and all(numeric_map(value, GROUP_KEYS) for value in roles.values()), "browser role")
        browser = row["groups"].get("browser", dict.fromkeys(GROUP_KEYS, 0))
        check(all(sum(value[key] for value in roles.values()) == browser[key] for key in GROUP_KEYS),
              "browser process accounting")
        check(numeric_map(row["shell_vma"], SHELL_VMA_KEYS) and
              row["shell_vma"]["readable"] + row["shell_vma"]["unreadable"] ==
              row["groups"].get("ming-shell", {}).get("processes", 0), "shell mapping coverage")
    return rows


def validate_user(data):
    check(isinstance(data, dict) and set(data) == {"passed", "stage", "events_ms", "launches", "switches_ms"},
          "desktop report fields")
    check(type(data["passed"]) is bool and data["stage"] in (*EVENTS, "entry", "failed"), "desktop result")
    events = data["events_ms"]
    check(isinstance(events, dict) and list(events) == list(EVENTS[:len(events)]) and all(map(unsigned, events.values()))
          and all(b > a for a, b in zip(events.values(), list(events.values())[1:])), "event order")
    check(isinstance(data["launches"], list) and len(data["launches"]) <= 4, "app launches")
    for index, row in enumerate(data["launches"]):
        check(isinstance(row, dict) and set(row) == {"app", "mode", "map_ms", "paint_ms", "focus_ms"}
              and row["app"] == APPS[index % 2] and row["mode"] == ("first" if index < 2 else "reopen")
              and all(unsigned(row[k]) for k in ("map_ms", "paint_ms", "focus_ms"))
              and row["map_ms"] <= row["paint_ms"] <= row["focus_ms"] <= 45_000, "launch report")
    switches = data["switches_ms"]
    check(isinstance(switches, list) and len(switches) <= 35
          and all(unsigned(value) and value <= 3000 for value in switches), "focus latency")
    if data["passed"]:
        check(data["stage"] == "done" and tuple(events) == EVENTS and len(data["launches"]) == 4
              and len(switches) >= 20 and events["idle"] - events["warmup"] >= 30_000
              and events["launch"] - events["idle"] >= 30_000 and events["cooldown"] - events["switch"] >= 60_000
              and events["reopen"] - events["cooldown"] >= 30_000 and events["done"] - events["recovery"] >= 30_000,
              "incomplete desktop workload")
    return data


def distribution(values):
    check(values, "empty distribution")
    seq = sorted(values)
    return {"mean": round(sum(seq) / len(seq), 2), "p50": seq[math.ceil(len(seq) * .50) - 1],
            "p95": seq[math.ceil(len(seq) * .95) - 1], "max": seq[-1], "min": seq[0]}


def summarize(rows, user, memory):
    validate_rows(rows, memory)
    validate_user(user)
    check(user["passed"], "incomplete desktop")
    summary = {}
    for phase in ("warmup", "idle", "launch", "switch", "cooldown", "reopen", "recovery"):
        part = [r for r in rows if r["phase"] == phase]
        check(part and (len(part) >= (12 if phase in ("warmup", "idle", "cooldown", "recovery") else 24 if phase == "switch" else 1)),
              "insufficient observations")
        for first, second in zip(part, part[1:]):
            check(0 < second["t_ms"] - first["t_ms"] <= 6000, "sampling stalled")
        totals = {}
        for key in ("pss_kib", "uss_kib", "rss_kib"):
            totals[key] = distribution([sum(g[key] for name, g in r["groups"].items() if name != "qa") for r in part])
        groups = {}
        for name in GROUPS:
            if any(name in r["groups"] for r in part):
                groups[name] = {key: distribution([r["groups"].get(name, {}).get(key, 0) for r in part])
                                for key in GROUP_KEYS}
        roles = {name: {key: distribution([r["browser_roles"].get(name, {}).get(key, 0) for r in part])
                        for key in GROUP_KEYS} for name in BROWSER_ROLES}
        shell_vma = {key: distribution([r["shell_vma"][key] for r in part]) for key in SHELL_VMA_KEYS}
        # Proc PSS counts mappings proportionally and does not partition MemAvailable.
        fields = {key: distribution([r["mem_kib"][key] for r in part]) for key in MEM_KEYS}
        used = distribution([r["mem_kib"]["MemTotal"] - r["mem_kib"]["MemAvailable"] for r in part])
        swap = distribution([r["mem_kib"]["SwapTotal"] - r["mem_kib"]["SwapFree"] for r in part])
        summary[phase] = dict(count=len(part), duration_sampled_ms=part[-1]["t_ms"] - part[0]["t_ms"],
                              used_kib=used, swap_used_kib=swap, totals_without_qa=totals, group_kib=groups,
                              mem_kib=fields, browser_roles=roles, shell_vma_private=shell_vma, unreadable_processes_max=max(r["unreadable"] for r in part),
                              sampler_ms=distribution([r["sample_ms"] for r in part]))
    for phase, aggregate in summary.items():
        start, stop = user["events_ms"][phase], user["events_ms"][EVENTS[EVENTS.index(phase) + 1]]
        check(all(start - 3000 <= r["t_ms"] <= stop + 3000 for r in rows if r["phase"] == phase),
              "phase and time mismatch")
        part = [r for r in rows if r["phase"] == phase]
        aggregate["pressure_us_delta"] = {key: part[-1]["psi_total_us"][key] - part[0]["psi_total_us"][key]
                                          for key in ("some", "full")}
        aggregate["vmstat_delta"] = {key: part[-1]["vmstat"][key] - part[0]["vmstat"][key] for key in VMSTAT}
        ticks = {key: part[-1]["cpu"][key] - part[0]["cpu"][key] for key in CPU_KEYS}
        check(0 <= ticks["busy_ticks"] <= ticks["total_ticks"], "cpu reset")
        aggregate["cpu_busy_pct"] = (round(100 * ticks["busy_ticks"] / ticks["total_ticks"], 3)
                                     if ticks["total_ticks"] else None)
        check(all(value >= 0 for key in ("pressure_us_delta", "vmstat_delta") for value in aggregate[key].values()),
              "counter reset")
    summary["focus_switch_ms"] = distribution(user["switches_ms"])
    return summary


def compare(base, candidate):
    check(base["passed"] and candidate["passed"] and base["pair"] == candidate["pair"]
          and base["firmware"] == candidate["firmware"] and base["memory_mib"] == candidate["memory_mib"],
          "unpaired runs")
    result = {}
    for phase in ("warmup", "idle", "switch", "cooldown", "recovery"):
        before, after = (r["summary"][phase] for r in (base, candidate))
        result[phase] = {key: {stat: after[key][stat] - before[key][stat] for stat in ("mean", "p95", "max")}
                         for key in ("used_kib", "swap_used_kib")}
        result[phase]["observed_process_pss_p50_delta_kib"] = (
            after["totals_without_qa"]["pss_kib"]["p50"] - before["totals_without_qa"]["pss_kib"]["p50"])
        result[phase]["partial_pss"] = bool(before["unreadable_processes_max"] or after["unreadable_processes_max"])
        result[phase]["group_pss_p50_delta_kib"] = {
            name: after["group_kib"].get(name, {}).get("pss_kib", {}).get("p50", 0) -
            before["group_kib"].get(name, {}).get("pss_kib", {}).get("p50", 0)
            for name in GROUPS}
        result[phase]["browser_role_pss_p50_delta_kib"] = {
            name: after["browser_roles"][name]["pss_kib"]["p50"] -
            before["browser_roles"][name]["pss_kib"]["p50"] for name in BROWSER_ROLES}
        result[phase]["browser_role_processes_p50_delta"] = {
            name: after["browser_roles"][name]["processes"]["p50"] -
            before["browser_roles"][name]["processes"]["p50"] for name in BROWSER_ROLES}
    return result
