"""Local permission decisions for participating Ming applications.

A native X11 process is not a sandbox. These decisions are checked at the
application's actual entry point and do not claim control over other binaries.
"""
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import stat
import time

NATIVE = {
    "ming-recorder": ("铭录", {"screen": "录制或截取屏幕", "microphone": "录制麦克风声音"}),
    "ming-share": ("Ming 互传", {"listen": "在选定的局域网开启临时共享"}),
}
TITLES = {"screen": "屏幕录制与截屏", "microphone": "麦克风", "listen": "局域网共享",
          "camera": "摄像头", "network": "网络", "location": "定位", "file": "文件与目录",
          "notifications": "通知", "background": "后台运行", "audio": "麦克风与声音"}
ACTIONS = {"allow": "已允许", "deny": "已拒绝", "ask": "恢复询问", "once": "仅允许本次",
           "use": "已授权请求", "stop": "授权结束", "revoke": "已撤回", "reset": "已恢复默认"}
APP_ID = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*(?:\.[A-Za-z_][A-Za-z0-9_-]*){2,}")
LIMIT = 128


def valid_app(key):
    return isinstance(key, str) and (key in NATIVE or (len(key) <= 255 and APP_ID.fullmatch(key)))


def _folder():
    root = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    folder = root / "ming" / "permissions"
    if not root.is_absolute() or folder.resolve() != folder:
        raise ValueError("无法安全读取权限目录。")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    info = os.fstat(fd)
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        os.close(fd)
        raise ValueError("请检查个人权限目录的所有者与访问权限。")
    return fd


def _open(folder, name, flags):
    fd = os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=folder)
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid()
            or info.st_mode & 0o077 or info.st_size > 128 * 1024):
        os.close(fd)
        raise ValueError("权限文件无效。")
    return fd


def _load(folder):
    try:
        fd = _open(folder, "access.json", os.O_RDONLY)
    except FileNotFoundError:
        return {"schema": 1, "rules": {}, "events": []}
    with os.fdopen(fd, encoding="utf-8") as source:
        state = json.loads(source.read(128 * 1024 + 1))
    if (not isinstance(state, dict) or state.get("schema") != 1
            or not isinstance(state.get("rules"), dict) or not isinstance(state.get("events"), list)
            or len(state["events"]) > LIMIT):
        raise ValueError("权限数据无法识别。")
    for key, rule in state["rules"].items():
        app, _, resource = key.partition("/")
        if (app not in NATIVE or resource not in NATIVE[app][1] or not isinstance(rule, dict)
                or rule.get("decision") not in ("ask", "allow", "deny")
                or not re.fullmatch("[a-f0-9]{24}", str(rule.get("generation")))):
            raise ValueError("应用授权记录无效。")
    for entry in state["events"]:
        if (not isinstance(entry, list) or len(entry) != 4 or type(entry[0]) is not int
                or not 0 <= entry[0] <= 253402300799 or not valid_app(entry[1])
                or entry[2] not in TITLES or entry[3] not in ACTIONS):
            raise ValueError("权限历史无法识别。")
    return state


def read():
    folder = _folder()
    try:
        return _load(folder)
    finally:
        os.close(folder)


def _save(folder, state):
    name = ".access-" + secrets.token_hex(12)
    fd = _open(folder, name, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(state, out, separators=(",", ":"))
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, "access.json", src_dir_fd=folder, dst_dir_fd=folder)
        os.fsync(folder)
    finally:
        try:
            os.unlink(name, dir_fd=folder)
        except FileNotFoundError:
            pass


def _change(fn):
    folder = _folder()
    try:
        fd = _open(folder, "lock", os.O_RDWR | os.O_CREAT)
        with os.fdopen(fd, "r+") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            state = _load(folder)
            result = fn(state)
            _save(folder, state)
            return result
    finally:
        os.close(folder)


def _log(state, app, resource, action):
    if not valid_app(app) or resource not in TITLES or action not in ACTIONS:
        raise ValueError("不支持的应用权限。")
    state["events"].append([int(time.time()), app, resource, action])
    state["events"] = state["events"][-LIMIT:]


def log_change(app, resource, action):
    _change(lambda state: _log(state, app, resource, action))


def clear_events():
    _change(lambda state: state["events"].clear())


def rule(state, app, resource):
    if app not in NATIVE or resource not in NATIVE[app][1]:
        raise ValueError("此应用未接入该权限。")
    return state["rules"].get(app + "/" + resource, {"decision": "ask", "generation": ""})


def _set(state, app, resource, answer):
    if answer not in ("allow", "deny", "ask"):
        raise ValueError("无效的授权操作。")
    rule(state, app, resource)
    state["rules"][app + "/" + resource] = {
        "decision": answer, "generation": secrets.token_hex(12)}
    _log(state, app, resource, answer)


def set_access(app, resource, answer, *, previous=None):
    def apply(state):
        current = rule(state, app, resource)
        # A first one-time grant materialises the implicit ask rule. A center
        # already open on that rule must still be able to stop the session.
        stop_once = (answer == "deny" and previous == {"decision": "ask", "generation": ""}
                     and current["decision"] == "ask")
        if previous is not None and current != previous and not stop_once:
            raise ValueError("权限已更改，请刷新后重试。")
        _set(state, app, resource, answer)
    _change(apply)


class Grant:
    def __init__(self, app, permissions):
        self.app = app
        self.generations = {key: item["generation"] for key, item in permissions.items()}

    def active(self):
        try:
            state = read()
            return all(generation and rule(state, self.app, key)["generation"] == generation
                       and rule(state, self.app, key)["decision"] != "deny"
                       for key, generation in self.generations.items())
        except (OSError, TypeError, ValueError, RecursionError):
            return False


def authorize(app, original, answer):
    """Commit consent once, under the same lock as changes from Settings."""
    if not original or answer not in ("allow", "deny", "once", "existing"):
        raise ValueError("需要明确选择权限。")

    def decide(state):
        current = {resource: rule(state, app, resource) for resource in original}
        if current != original:
            raise ValueError("权限已更改，请重新发起操作。")
        if any(item["decision"] == "deny" for item in current.values()):
            for resource, item in current.items():
                if item["decision"] == "deny":
                    _log(state, app, resource, "deny")
            return None
        for resource, item in current.items():
            if item["decision"] == "ask":
                if answer == "existing":
                    raise ValueError("需要用户确认。")
                if answer == "once":
                    # Persist only an ask rule, never a reusable grant. Give even
                    # the first request an epoch so a missing file stops its use.
                    if not item["generation"]:
                        state["rules"][app + "/" + resource] = {
                            "decision": "ask", "generation": secrets.token_hex(12)}
                    _log(state, app, resource, "once")
                else:
                    _set(state, app, resource, answer)
        if answer == "deny":
            return None
        for resource in current:
            _log(state, app, resource, "use")
        return Grant(app, {key: rule(state, app, key) for key in current})
    return _change(decide)


def request(parent, app, resources, finish):
    """Only display consent for an explicit feature request in a native app."""
    from gi.repository import Gtk
    try:
        state = read()
        permissions = {key: rule(state, app, key) for key in resources}
    except (OSError, TypeError, ValueError, RecursionError):
        finish(None, "无法读取权限，已取消操作。")
        return

    def respond(answer):
        try:
            grant = authorize(app, permissions, answer)
        except (OSError, TypeError, ValueError, RecursionError):
            finish(None, "未能确认授权，请重试。")
        else:
            finish(grant, "" if grant else "权限已拒绝，可在「设置 → 安全 → 应用权限」调整。")

    pending = [key for key, value in permissions.items() if value["decision"] == "ask"]
    if not pending or any(item["decision"] == "deny" for item in permissions.values()):
        respond("existing")
        return
    name, purposes = NATIVE[app]
    message = "、".join(purposes[key] for key in pending)
    dialog = Gtk.MessageDialog(transient_for=parent, modal=True, destroy_with_parent=True,
                               text=f"允许{name}{message}吗？",
                               secondary_text="可随时在「设置 → 安全 → 应用权限」撤回。关闭此窗口将取消本次操作。")
    dialog.add_button("拒绝", 1)
    dialog.add_button("允许一次", 2)
    dialog.add_button("始终允许", 3)
    dialog.set_default_response(2)

    def response(widget, code):
        widget.destroy()
        if code in (1, 2, 3):
            respond({1: "deny", 2: "once", 3: "allow"}[code])
        else:
            finish(None, "本次操作已取消。")

    dialog.connect("response", response)
    dialog.present()
