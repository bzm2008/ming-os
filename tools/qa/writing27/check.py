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


def firefox_trials(state, root, shot, result):
    """Matched trials on the CI-only page. Never export raw event or buffer logs."""
    sys.path.insert(0, "/ime")
    from ming_ime import controller
    from gi.repository import GLib

    half = ("punctuation", "HalfWidthPuncAfterLetterOrNumber")
    mode = ("pinyin", "PreeditMode")
    cursor = ("pinyin", "PreeditCursorPositionAtBeginning")

    def option(key, value=None):
        addon, name = key
        uri = "fcitx://config/addon/" + addon
        if value is not None:
            data = GLib.Variant("a{sv}", {name: GLib.Variant("s", value)})
            controller("SetConfig", "(sv)", uri, data)
        actual = controller("GetConfig", "(s)", uri)[0][name]
        if value is not None and actual != value:
            raise ValueError("IME option readback failed")
        return actual

    defaults = {key: option(key) for key in (half, mode, cursor)}
    result["configured"] = {key[1]: value for key, value in defaults.items()}
    trials = result["firefox_trials"] = {}

    def trial(name, toggle=False):
        # Keep both the committed Chinese text and the discarded spelling fixed.
        data = trials[name] = {}
        clear_field(state)
        xdo("type", "--delay", "200", "wangluo")
        xdo("key", "space")
        wait(lambda: state().get("text") == "网络")
        xdo("type", "--delay", "200", "shi")
        wait(lambda: candidate(root))
        time.sleep(.4)
        data["inline_composition"] = bool(state().get("composing"))
        shot(name + "-preedit")
        xdo("key", "Escape")
        wait(lambda: not candidate(root) and state().get("text") == "网络")
        time.sleep(.6)
        if toggle:
            xdo("key", "ctrl+space")
            wait(lambda: command("fcitx5-remote") == "1")
            xdo("key", "ctrl+space")
            time.sleep(1.5)
        wait(lambda: command("fcitx5-remote", "-n") == "pinyin")
        xdo("key", "comma")
        data["after_escape"] = comma_result(state)
        shot(name + "-comma")
        if data["after_escape"] == "ascii":
            # Pinyin's cancelLast() has a special correction for a punctuation
            # bypass after Latin/digit input. A plain editor undo cannot do this.
            xdo("key", "BackSpace")
            time.sleep(.4)
            data["backspace_corrected"] = state().get("text") == "网络，"
        clear_field(state)
        xdo("key", "3")
        wait(lambda: state().get("text") == "3")
        xdo("key", "period")
        time.sleep(.4)
        data["after_digit"] = {"3.": "ascii", "3。": "fullwidth"}.get(state().get("text"), "other")

    trial("ordinary-pace")
    trial("toggle", toggle=True)
    # A/B using official Fcitx options in this one disposable account. Restore
    # each before testing the next. These trials cannot replace baseline results.
    for name, key, value in (("strict-zh", half, "False"), ("preview", mode, "CommitPreview"),
                             ("cursor-end", cursor, "False"), ("external", mode, "No")):
        try:
            option(key, value)
            trial(name)
        finally:
            option(key, defaults[key])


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


def exercise(stack, target, result):
    def step(name):
        result["stage"] = name
        print(target, name, flush=True)

    def shot(name):
        subprocess.run(["scrot", f"/proof/{target}-{name}.png"], check=True, timeout=5)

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
    xdo("type", "--delay", "70", "wangluo")
    try:
        result["candidate_xywh"] = wait(lambda: candidate(root), 2)
    except TimeoutError:
        result["candidate_xywh"] = None
    shot("candidate")
    # Keep testing actual conversion even when placement is wrong.
    if result["candidate_xywh"]:
        x, y, w, h = result["candidate_xywh"]
        visible = x >= 0 and y >= 0 and x + w <= 1440 and y + h <= 900
        if target == "qt6":
            visible &= 620 <= y < result["editor_top"]
        if visible:
            result["checks"].append("candidate_placement")

    step("commit_wangluo")
    xdo("key", "space")
    expect("网络")
    if target == "qt6":
        step("undo_commit")
        xdo("key", "ctrl+z")
        expect("")
        step("recommit")
        xdo("type", "--delay", "60", "wangluo")
        xdo("key", "space")
        expect("网络")

    step("escape")
    xdo("type", "--delay", "60", "shi")
    wait(lambda: candidate(root))
    if target == "firefox":
        # Capture the actual synthetic preedit before cancelling it.
        wait(lambda: state().get("composing"))
        shot("shi-preedit")
    xdo("key", "Escape")
    wait(lambda: not candidate(root))
    expect("网络")
    if target == "firefox":
        time.sleep(.6)
        wait(lambda: state().get("text") == "网络")
        wait(lambda: command("fcitx5-remote", "-n") == "pinyin")
        result["pinyin_after_escape"] = True
        step("comma_after_escape")
        shot("cancelled-shi")
        xdo("key", "comma")
        result["after_escape"] = comma_result(state)
        shot("after-escape")
        if result["after_escape"] == "fullwidth":
            result["checks"].append("comma_after_escape")
        step("control_without_escape")
        clear_field(state)
        xdo("type", "--delay", "70", "wangluo")
        xdo("key", "space")
        wait(lambda: state().get("text") == "网络")
    step("chinese_comma")
    xdo("key", "comma")
    if target == "firefox":
        result["without_escape"] = comma_result(state)
        shot("without-escape")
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
    if target == "firefox":
        step("punctuation_trials")
        firefox_trials(state, root, shot, result)
        if (result["after_escape"] != "fullwidth"
                or result["firefox_trials"]["ordinary-pace"]["after_escape"] != "fullwidth"):
            result["stage"] = "comma_after_escape"
            return
    if "candidate_placement" not in result["checks"]:
        result["stage"] = "candidate_placement"
        return
    result.update(passed=True, stage="done")


def main(target):
    if (target not in ("qt6", "papyrus", "notes", "firefox") or os.getuid() == 0
            or not Path("/.dockerenv").is_file() or os.listdir("/sys/class/net") != ["lo"]
            or not Path.home().match("/tmp/ming-writing.????????/" + target)
            or Path.cwd() != Path.home() or not os.environ.get("DISPLAY")):
        raise SystemExit("CI session required")
    result = dict(target=target, passed=False, checks=[], stage="setup")
    with ExitStack() as stack:
        try:
            exercise(stack, target, result)
        except Exception as exc:
            result["error"] = type(exc).__name__
            if result["stage"] not in ("setup", "engine", "empty_editor"):
                subprocess.run(["scrot", f"/proof/{target}-failure.png"], timeout=5, check=False)
        finally:
            report = json.dumps(result, indent=2)
            Path(f"/proof/{target}.json").write_text(report + "\n")
            print(report, flush=True)
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
