"""Closed report vocabulary for the offline desktop application comparison."""
import hashlib
import math
import re
import statistics

MODES = ("first", "warm1", "warm2")
APPS = ("browser", "tea")
ACTIONS = {
    "browser": ("map", "paint", "home", "page", "input", "tab", "second", "switch", "restore",
                "offline", "recover", "close"),
    "tea": ("map", "paint", "input", "ready", "close"),
}
SNAPS = ("home", "page", "input", "tab", "second", "restore", "offline", "recover", "tea", "clear")
STAGES = ("entry", "ready", "launch", "map", "paint", "home", "address", "page", "input", "tab",
          "second", "switch", "restore", "offline", "recover", "tea", "tea-input", "tea-copy", "clear", "close", "finished")
COLORS = {"one": (27, 111, 124), "typed": (124, 55, 169), "two": (184, 81, 39)}
TEXT = "73964182"
SWITCHES = 10
ERROR_TITLES = ("页面加载出错", "载入页面时发生问题", "加载页面时发生问题", "页面载入出错",
                "无法连接", "Problem loading page", "无法访问")
# Identical heading "连接失败" on both native 1280x724 error captures
# from run 52935443493. Excludes the variable host/port and Firefox chrome.
REFUSAL_SHA = "e045c671742c1c9c8cdfbd102d1ffbdb4e4cc63451a158728b23a2431ec93f68"


def check(ok, reason="unexpected application observation"):
    if not ok:
        raise ValueError(reason)


def split_request(text):
    """Strip only a trailing retry ordinal; the original contract validates the pin."""
    match = re.fullmatch(
        r"(compare [1-9][0-9]{5,15} [0-9a-f]{40} [0-9a-f]{64} [1-9][0-9]{8,9})(?: (0[1-9]|[1-9][0-9]))?\n",
        text)
    check(match, "expected immutable comparison and optional retry 01-99")
    return match[1]+"\n", match[2]


def refusal_heading(image):
    return (image.size == (1280, 724) and
            hashlib.sha256(image.crop((474, 354, 608, 401)).convert("RGB").tobytes()).hexdigest() == REFUSAL_SHA)


def refusal_page(title, image):
    return (any(value in title for value in ERROR_TITLES) and refusal_heading(image)
            and not any(colored(image, tag) for tag in COLORS))


def fixture(name):
    check(name in ("one", "two"))
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<title>MingLoop-{name}</title><style>
body{{background:rgb{COLORS[name]};color:white;font:24px sans-serif;margin:12vh 12vw}}
input{{padding:12px;font-size:24px;width:60%}}</style>
<h1>若蘅 · 本机测试页 {name}</h1><p>离线测试 · 仅使用合成数据</p>
<input autofocus autocomplete="off" aria-label="本地输入">
<script>
const field = document.querySelector("input");
field.addEventListener("input", () => {{
 if (field.value === "{TEXT}") {{
  document.body.style.background="rgb{COLORS["typed"]}";
  document.title="MingLoop-typed";
 }}
}});
</script></html>""".encode()


def colored(image, tag):
    # Ignore the browser toolbar and text near the upper left. A title change
    # alone cannot establish that the selected tab has actually painted.
    w, h = image.size
    expected = COLORS[tag]
    return sum(max(abs(a-b) for a,b in zip(expected, image.getpixel((x*w//10, y*h//10)))) <= 4
               for x in (1, 5, 8) for y in (6, 7, 8, 9)) >= 9


def series(values):
    seq = sorted(values)
    check(seq)
    out = {"n": len(seq), "values": values, "median": statistics.median(seq), "max": seq[-1]}
    if len(seq) >= 20:
        out["p95"] = seq[math.ceil(len(seq)*.95)-1]
    return out


def validate(data):
    check(set(data) == {"stage", "passed", "runs"} and data["stage"] in STAGES
          and type(data["passed"]) is bool and type(data["runs"]) is list and len(data["runs"]) <= 6)
    for i, row in enumerate(data["runs"]):
        app, mode = APPS[i//3], MODES[i%3]
        check(set(row) == {"app", "mode", "started", "ended", "actions", "cpu_ms", "family_processes",
                           "changed_pixels", "cleared_pixels"})
        check(row["app"] == app and row["mode"] == mode and type(row["actions"]) is dict)
        check(all(type(row[key]) is int and 0 <= row[key] < 2**48 for key in row.keys()-{"app","mode","actions"}))
        actions = row["actions"]
        check(list(actions) == list(ACTIONS[app][:len(actions)]))
        for name, times in actions.items():
            count = SWITCHES if name == "switch" else 1
            check(isinstance(times, list) and 0 < len(times) <= count
                  and all(type(ms) is int and 0 <= ms <= 120000 for ms in times))
            if data["passed"]:
                check(len(times) == count)
        if data["passed"]:
            check(tuple(actions) == ACTIONS[app] and row["started"] < row["ended"]
                  and row["family_processes"] > 0 and row["cpu_ms"] > 0)
            check(actions["paint"][0] >= actions["map"][0])
            if app == "tea":
                check(min(row["changed_pixels"], row["cleared_pixels"]) >= 60
                      and actions["ready"][0] >= actions["paint"][0])
    if data["passed"]:
        check(data["stage"] == "finished" and len(data["runs"]) == 6)
    return data


def owner_family(data, observations):
    """Independent, user-side samples tied to an already verified X11 owner."""
    check(validate(data)["passed"] and set(observations) == set(MODES))
    result = {}
    for run in data["runs"]:
        if run["app"] != "tea":
            continue
        seq = observations[run["mode"]]
        check(type(seq) is list and 1 <= len(seq) <= 10)
        previous = run["started"]
        for v in seq:
            check(type(v) is dict and set(v)=={"t_ms","processes","readable","pss_kib","uss_kib","rss_kib"})
            check(all(type(a) is int and 0<=a<2**48 for a in v.values()))
            check(previous < v["t_ms"] < run["ended"] and 0<=v["readable"]<=v["processes"]<=256)
            check(v["uss_kib"]<=v["pss_kib"]<=v["rss_kib"])
            previous = v["t_ms"]
        result[run["mode"]]=seq
    return result


def summarize(data, rows, owner=None):
    check(validate(data)["passed"])
    result = {}
    for app in APPS:
        runs = [r for r in data["runs"] if r["app"] == app]
        metrics = {}
        for run in runs:
            samples = [r for r in rows if run["started"] <= r["t_ms"] < run["ended"]]
            groups = [r["groups"][app] for r in samples if app in r["groups"]]
            if app == "tea" and owner is not None:
                groups = owner[run["mode"]]
            complete = [g for g in groups if g["readable"] == g["processes"] > 0]
            check(complete, "no complete application memory samples")
            metrics[run["mode"]] = dict(
                pss_kib=series([g["pss_kib"] for g in complete]), uss_kib=series([g["uss_kib"] for g in complete]),
                method="window-owner-psutil" if app=="tea" and owner is not None else "census",
                partial_samples=len(groups)-len(complete), app_live_family_cpu_ms=run["cpu_ms"],
                processes=run["family_processes"],
                preallocated=[r["browser_roles"].get("preallocated", {}).get("processes", 0)
                              for r in samples] if app == "browser" else [],
                min_available_kib=min(r["mem_kib"]["MemAvailable"] for r in samples))
            if app == "browser":
                start = run["started"]+run["actions"]["home"][0]
                idle = [r for r in samples if start+500 <= r["t_ms"] < start+5000 and "browser" in r["groups"]]
                metrics[run["mode"]]["home_preallocated"] = [
                    r["browser_roles"].get("preallocated", {}).get("processes", 0) for r in idle]
                metrics[run["mode"]]["home_pss_kib"] = [
                    r["groups"]["browser"]["pss_kib"] for r in idle
                    if r["groups"]["browser"]["readable"] == r["groups"]["browser"]["processes"]]
        for name in ACTIONS[app]:
            if name == "switch":
                metrics[name] = series([v for run in runs for v in run["actions"][name]])
            else:
                metrics[name] = {"first_ms": runs[0]["actions"][name][0],
                                 "warm_ms": series([r["actions"][name][0] for r in runs[1:]])}
        result[app] = metrics
    return result
