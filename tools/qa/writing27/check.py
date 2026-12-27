"""One target per fresh offline Xvfb session. Never store window titles or raw buffers."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.parse import unquote

from Xlib import X, display, error


def command(*args):
    return subprocess.run(args, universal_newlines=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5).stdout.strip()


def xdo(*args):
    subprocess.run(["xdotool", *args], check=True, timeout=6)
    time.sleep(.16)


def wait(probe, seconds=5):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = probe()
        if value:
            return value
        time.sleep(.1)
    raise TimeoutError()


def launch(stack, *args, **kwargs):
    child = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kwargs)

    def stop():
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()

    stack.callback(stop)
    return child


def start_editor(stack, target):
    if target == "firefox":
        profile = Path.home() / "profile"
        profile.mkdir()
        (profile / "user.js").write_text(
            'user_pref("browser.shell.checkDefaultBrowser", false);\n'
            'user_pref("browser.aboutwelcome.enabled", false);\n'
            'user_pref("browser.startup.homepage_override.mstone", "ignore");\n'
            'user_pref("datareporting.policy.dataSubmissionPolicyBypassNotification", true);\n'
            'user_pref("browser.newtabpage.enabled", false);\n')
        editor = launch(stack, "firefox-esr", "--no-remote", "--new-instance", "--profile",
                        profile, "--kiosk", "file:///qa/firefox.html")
    else:
        env = os.environ.copy()
        if target == "qt6":
            env["QT_SCALE_FACTOR"] = "2"
        editor = launch(stack, sys.executable, "-IB", "/qa/editors.py", target, env=env)

    def find_window():
        if editor.poll() is not None:
            raise ChildProcessError()
        ids = command("xdotool", "search", "--onlyvisible", "--name", "^MingWriting-").splitlines()
        return ids[0] if ids else None

    wid = wait(find_window, 35)
    if target == "qt6":
        xdo("windowmove", wid, "24", "832")
    elif target == "firefox":
        xdo("windowmove", wid, "0", "0", "windowsize", wid, "1440", "900")
    xdo("windowfocus", "--sync", wid)
    if target == "firefox":
        time.sleep(1)
        xdo("mousemove", "--window", wid, "150", "876", "click", "1")

    def state():
        if editor.poll() is not None:
            raise ChildProcessError()
        if target == "firefox":
            title = command("xdotool", "getwindowname", wid)
            if title.startswith("MingWriting-composing-"):
                return {"composing": True, "focused": True}
            match = re.match(r"^MingWriting-active-(.*?)-end", title)
            return {"text": unquote(match[1]), "focused": True} if match else {}
        path = Path("state.json")
        return json.loads(path.read_text()) if path.exists() else {}

    wait(lambda: state().get("text") == "" and state().get("focused"))
    return state


def comma_result(state):
    wait(lambda: state().get("text") != "网络" and state().get("focused"))
    time.sleep(.25)
    return {"网络，": "fullwidth", "网络,": "ascii"}.get(state().get("text"), "other")


def clear_field(state):
    xdo("key", "ctrl+a")
    # BackSpace can trigger the Pinyin engine's punctuation correction.
    xdo("key", "Delete")
    wait(lambda: state().get("text") == "")


# The string representation is defined by FCITX_CONFIG_ENUM_NAME_WITH_I18N,
# not the spelling of the C++ enumerators. Each case has a fresh HOME and bus.
APPS = {"qt6", "papyrus", "notes", "firefox"}
DEFAULT_CASES = APPS | {app + "-comma-first" for app in APPS} | {
    "qt6-undo", "firefox-ordinary", "firefox-toggle"}
CONTROL_MODES = {
    "firefox": {},
    "firefox-ordinary": {},
    "firefox-comma-first": {},
    "firefox-toggle": {},
    "firefox-strict-zh": {"HalfWidthPuncAfterLetterOrNumber": "False"},
    "firefox-preview": {"PreeditMode": "Commit preview"},
    "firefox-cursor-end": {"PreeditCursorPositionAtBeginning": "False"},
    "firefox-external": {"PreeditMode": "Do not show"},
}
ADDONS = {"punctuation": ("HalfWidthPuncAfterLetterOrNumber",),
          "pinyin": ("PreeditMode", "PreeditCursorPositionAtBeginning")}


def expected_options(case, control):
    settings = {"PreeditMode": "Commit preview", "HalfWidthPuncAfterLetterOrNumber": "True",
                "PreeditCursorPositionAtBeginning": "True"}
    if control:
        settings.update(PreeditMode="Composing pinyin")
        settings.update(CONTROL_MODES[case])
    return settings


def prepare_control(case):
    from ming_ime import atomic, patch, read

    options = expected_options(case, True)
    for addon, names in ADDONS.items():
        path = Path.home() / ".config/fcitx5/conf" / (addon + ".conf")
        atomic(path, patch(read(path), {("", key): options[key] for key in names}))


def readback(case, result):
    from ming_ime import controller

    # Query after the first sequence so looking up a plugin cannot warm it up.
    settings = result["configured"] = {}
    for addon, names in ADDONS.items():
        config = controller("GetConfig", "(s)", "fcitx://config/addon/" + addon)[0]
        settings.update({name: config[name] for name in names})
    result["option_verified"] = settings == expected_options(case, result["experimental"])
    if not result["option_verified"]:
        raise ValueError("IME option readback failed")


def punctuation(case, state, root, shot, result):
    # Start with exactly one committed 网络 and no prior punctuation.
    ordinary = case == "firefox-ordinary"
    result["first_sequence"] = "comma" if case.endswith("-comma-first") else "escape"
    result["delay_ms"] = [200, 200] if ordinary else [70, 60]

    def recommit():
        clear_field(state)
        xdo("type", "--delay", "200" if ordinary else "70", "wangluo")
        xdo("key", "space")
        wait(lambda: state().get("text") == "网络")

    def cancel(name):
        result["stage"] = name
        xdo("type", "--delay", "200" if ordinary else "60", "shi")
        wait(lambda: candidate(root))
        if case.startswith("firefox") and case != "firefox-external":
            wait(lambda: state().get("composing"))
        shot(name + "-shi")
        xdo("key", "Escape")
        wait(lambda: not candidate(root) and state().get("text") == "网络")
        time.sleep(.6)
        wait(lambda: state().get("text") == "网络")
        wait(lambda: command("fcitx5-remote", "-n") == "pinyin")
        result["checks"].append(name)
        if case == "firefox-toggle":
            xdo("key", "ctrl+space")
            wait(lambda: command("fcitx5-remote") == "1")
            xdo("key", "ctrl+space")
            wait(lambda: command("fcitx5-remote", "-n") == "pinyin")
            time.sleep(1.5)
        shot(name + "-cancelled")
        xdo("key", "comma")
        outcome = comma_result(state)
        shot(name + "-comma")
        return outcome

    if case.endswith("-comma-first"):
        xdo("key", "comma")
        result["cold_without_escape"] = comma_result(state)
        shot("cold-comma")
        recommit()

    result["after_escape"] = cancel("escape")
    if result["after_escape"] == "ascii":
        # Fcitx Pinyin's cancelLast() can change a skipped punctuation to full
        # width on BackSpace. This diagnostic never changes the recorded grade.
        xdo("key", "BackSpace")
        time.sleep(.4)
        result["backspace_corrected"] = state().get("text") == "网络，"
        shot("backspace")
    recommit()
    result["repeat_after_escape"] = cancel("repeat_escape")
    recommit()
    xdo("key", "comma")
    result["without_escape"] = comma_result(state)
    shot("without-escape")
    result["stage"] = "option_readback"
    readback(case, result)


def candidate(root):
    # No WM, panel or unrelated clients on this display. The editor stays mapped
    # while Fcitx creates a transient override-redirect candidate window.
    for child in reversed(root.query_tree().children):
        try:
            a = child.get_attributes()
            if a.map_state != X.IsViewable or not a.override_redirect:
                continue
            g = child.get_geometry()
            if g.width >= 110 and 24 <= g.height <= 220:
                return [g.x, g.y, g.width, g.height]
        except (error.BadWindow, error.BadDrawable):
            continue
    return None


def exercise(stack, case, result):
    target = case.split("-", 1)[0]
    sys.path.insert(0, "/ime")
    if result["experimental"]:
        prepare_control(case)

    def step(name):
        result["stage"] = name
        print(case, name, flush=True)

    def shot(name):
        subprocess.run(["scrot", f"/proof/{result['target']}-{name}.png"], check=True, timeout=5)

    def expect(value):
        wait(lambda: state().get("text") == value)
        result["checks"].append(result["stage"])

    step("engine")
    root = display.Display().screen().root
    launch(stack, "fcitx5", "-D", "-u", "classicui")
    # CurrentIM can be empty until a client actually acquires focus.
    wait(lambda: subprocess.run(["fcitx5-remote", "--check", "-n"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                timeout=4).returncode == 0, 12)
    step("empty_editor")
    state = start_editor(stack, target)
    if target == "qt6":
        result["scale"] = state()["scale"]
        result["editor_top"] = state()["top"]
        if result["scale"] != 2 or not 824 <= result["editor_top"] <= 840:
            raise ValueError()

    step("activate_pinyin")
    subprocess.run(["fcitx5-remote", "-c"], check=True, timeout=4)
    time.sleep(.4)
    xdo("key", "ctrl+space")
    wait(lambda: command("fcitx5-remote", "-n") == "pinyin")
    time.sleep(1.5)
    wait(lambda: not candidate(root))

    step("candidate")
    xdo("type", "--delay", "200" if case == "firefox-ordinary" else "70", "wangluo")
    try:
        result["candidate_xywh"] = wait(lambda: candidate(root), 2)
    except TimeoutError:
        result["candidate_xywh"] = None
    shot("candidate")
    # Keep testing actual conversion even when placement is wrong.
    if result["candidate_xywh"]:
        x, y, w, h = result["candidate_xywh"]
        visible = x >= 0 and y >= 0 and x + w <= 1440 and y + h <= 900
        # With a dedicated spelling row, the popup must expand away from
        # the text. Coordinates are physical pixels in this fixed 1440x900 lab.
        if expected_options(case, result["experimental"])["PreeditMode"] != "Composing pinyin":
            visible &= h >= 70
        if target == "qt6":
            visible &= 620 <= y < result["editor_top"] and 820 <= y + h <= 852
        elif target == "firefox":
            visible &= 840 <= y + h <= 864
        elif target == "papyrus":
            visible &= 250 <= y <= 290 and y + h <= 610
        elif target == "notes":
            visible &= 200 <= y <= 245 and y + h <= 525
        if visible:
            result["checks"].append("candidate_placement")

    step("commit_wangluo")
    xdo("key", "space")
    expect("网络")
    if case == "qt6-undo":
        step("undo_commit")
        xdo("key", "ctrl+z")
        expect("")
        step("recommit")
        xdo("type", "--delay", "60", "wangluo")
        xdo("key", "space")
        expect("网络")

    punctuation(case, state, root, shot, result)
    step("chinese_comma")
    expect("网络，")
    step("mixed_latin_digits")
    xdo("key", "ctrl+space")
    wait(lambda: command("fcitx5-remote") == "1")
    xdo("type", "--delay", "50", "ming27")
    expect("网络，ming27")
    step("long_composition")
    xdo("key", "ctrl+space")
    wait(lambda: command("fcitx5-remote", "-n") == "pinyin")
    xdo("type", "--delay", "55", "dakaixitongshezhi")
    shot("sentence")
    xdo("key", "space")
    expect("网络，ming27打开系统设置")
    step("chinese_period")
    text = "网络，ming27打开系统设置。"
    xdo("key", "period")
    expect(text)
    if target in ("papyrus", "notes"):
        step("local_save")
        xdo("key", "ctrl+s")
        wait(lambda: state().get("saved") == text)
        result["checks"].append("local_save")
    shot("committed")

    if target == "qt6":
        # Select the first item before and after paging. A visible change alone
        # could be a blinking caret, so require distinct committed characters.
        for page in (1, 2):
            step(f"candidate_page_{page}")
            xdo("type", "--delay", "60", "shi")
            wait(lambda: candidate(root))
            if page == 2:
                xdo("key", "Page_Down")
            shot(f"page-{page}")
            xdo("key", "1")
            wait(lambda: re.fullmatch(re.escape(text) + r"[\u3400-\u9fff]", state()["text"]))
            selected = state()["text"][-1]
            if page == 1:
                first = selected
                xdo("key", "BackSpace")
                expect(text)
            elif first == selected:
                raise ValueError()
            else:
                result["checks"].append("distinct_page_commits")
                shot("page-2-commit")
    step("decimal")
    clear_field(state)
    xdo("key", "3")
    wait(lambda: state().get("text") == "3")
    xdo("key", "period")
    time.sleep(.4)
    result["after_digit"] = {"3.": "ascii", "3。": "fullwidth"}.get(state().get("text"), "other")
    shot("decimal")
    result["comma_after_escape_ok"] = (result["after_escape"] == "fullwidth"
                                       and result["repeat_after_escape"] == "fullwidth")
    # Grade experimental alternatives against the same punctuation rules.
    # Record a completed comparison separately from a passing result.
    result["comparison_complete"] = True
    if result["comma_after_escape_ok"]:
        result["checks"].append("both_escape_commas")
    if result["after_digit"] != "ascii":
        return
    if case.endswith("-comma-first") and result["cold_without_escape"] != "fullwidth":
        result["stage"] = "cold_without_escape"
        return
    if not result["comma_after_escape_ok"]:
        result["stage"] = "comma_after_escape"
        return
    result["checks"].append("decimal")
    if "candidate_placement" not in result["checks"]:
        result["stage"] = "candidate_placement"
        return
    if not result["experimental"] and case in APPS:
        # Keep the punctuation trial independent. Select wbx only afterwards.
        # A full four-key code can commit automatically when unambiguous.
        step("wubi_activate")
        clear_field(state)
        subprocess.run(["fcitx5-remote", "-s", "wbx"], timeout=5, check=True)
        wait(lambda: command("fcitx5-remote", "-n") == "wbx")
        time.sleep(1.5)
        wait(lambda: not candidate(root))
        step("wubi_placement")
        xdo("type", "--delay", "70", "wq")
        x, y, w, h = wait(lambda: candidate(root))
        result["wubi_xywh"] = [x, y, w, h]
        shot("wubi-candidates")
        if not (x >= 0 and y >= 0 and x+w <= 1440 and y+h <= 900):
            raise ValueError("wbx candidates off-screen")
        result["checks"].append("wubi_visible")
        step("wubi_commit")
        xdo("type", "--delay", "70", "vb")
        if candidate(root):
            xdo("key", "space")
        expect("你好")
        shot("wubi-committed")
        if target in ("papyrus", "notes"):
            step("wubi_save")
            xdo("key", "ctrl+s")
            wait(lambda: state().get("saved") == "你好")
            result["checks"].append("wubi_save")
    result.update(passed=True, stage="done")


def main(target):
    control = target.startswith("control-")
    case = target[len("control-"):] if target.startswith("control-") else target
    if (case not in (CONTROL_MODES if control else DEFAULT_CASES) or os.getuid() == 0
            or not Path("/.dockerenv").is_file() or os.listdir("/sys/class/net") != ["lo"]
            or not Path.home().match("/tmp/ming-writing.????????/" + target)
            or Path.cwd() != Path.home() or not os.environ.get("DISPLAY")):
        raise SystemExit("CI session required")
    result = dict(target=target, passed=False, checks=[], stage="setup",
                  experimental=control)
    with ExitStack() as stack:
        try:
            exercise(stack, case, result)
        except Exception as exc:
            result["error"] = type(exc).__name__
            if result["stage"] not in ("setup", "engine", "empty_editor"):
                subprocess.run(["scrot", f"/proof/{target}-failure.png"], timeout=5, check=False)
        finally:
            report = json.dumps(result, indent=2)
            Path(f"/proof/{target}.json").write_text(report + "\n")
            print(report, flush=True)
    # Report failing controls as failures even when the measurement completed.
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
