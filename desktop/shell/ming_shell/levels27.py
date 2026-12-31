"""Session controls. All operations are synchronous, for use on worker threads.

A target describes one physical route, not just the current default. Never retry
on a different backend once a write has been issued.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time


BACKLIGHT = "/sys/class/backlight"
DRM = "/sys/class/drm"
MIN_LIGHT = 5
_CHANGE = "设备已切换，已取消调节。"
_LOCKS = {key: threading.Lock() for key in ("volume", "brightness", "ddc", "software")}


def run(argv):
    try:
        proc = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, errors="replace", env={**os.environ, "LC_ALL": "C"},
                              timeout=6 if argv[0] == "ddcutil" else 1.5)
        return proc.returncode, proc.stdout if not proc.returncode else proc.stderr
    except FileNotFoundError:
        return 127, ""
    except (OSError, subprocess.SubprocessError):
        return -1, ""


def _state(reason="", **fields):
    return {**dict(ok=not reason, available=not reason, level=None, minimum=0,
                   label="", target="", muted=False, reason=reason), **fields}


def _failed(state, reason):
    return dict(state, ok=False, reason=reason, write_failed=True)


def _text(path):
    try:
        return path.read_text().strip()
    except (OSError, UnicodeError):
        return ""


def _panel_name(name):
    return bool(re.match(r"card\d+-(eDP|LVDS|DSI)(-|$)", name, re.I))


def backlight(root=BACKLIGHT):
    """Prefer a panel link, then the panel's GPU, then native hardware."""
    root = Path(root)
    drm = root.parent / "drm"
    panels = [p for p in drm.glob("card*-*") if _panel_name(p.name)]
    connected = [p.resolve() for p in panels if _text(p / "status") == "connected"]
    if panels and not connected and all(_text(p / "status") == "disconnected" for p in panels):
        return _state("内屏未连接，请使用外接屏设置。")
    candidates = []
    for entry in root.glob("*"):
        try:
            limit = int(_text(entry / "max_brightness"))
            requested = int(_text(entry / "brightness"))
            actual = _text(entry / "actual_brightness")
            raw = int(actual) if actual else requested
            if not (limit > 0 and 0 <= raw <= limit and 0 <= requested <= limit):
                continue
            real = entry.resolve()
            device = (entry / "device").resolve()
        except (OSError, RuntimeError, ValueError):
            continue
        if any(_panel_name(p.name) and p not in connected for p in real.parents) and panels:
            continue
        direct = any(p in real.parents or p == device for p in connected)
        gpu = any(p.parent in real.parents or device in p.parents for p in connected)
        kind = {"raw": 3, "platform": 2, "firmware": 1}.get(_text(entry / "type"), 0)
        score = (direct, gpu, kind, limit, entry.name)
        value = _state(level=round(100 * raw / limit), label="内置显示屏", description=entry.name,
                       target=str(real), device=entry.name, maximum=limit, raw=raw,
                       requested_raw=requested,
                       minimum=min(99, max(MIN_LIGHT, round(100 / limit))), backend="sysfs")
        candidates.append((score, value))
    if not candidates:
        return _state("未检测到可用的内屏背光。")
    return max(candidates, key=lambda item: item[0])[1]


def _light_write(before, value, runner, root):
    limit = before["maximum"]
    raw = max(1, (MIN_LIGHT * limit + 99) // 100, round(value * limit / 100))
    if raw == before["raw"] and raw == before["requested_raw"]:
        return before
    # Resolve once. In particular, do not follow a replacement class symlink
    # between discovery and the write when a GPU disappears during resume.
    path = Path(before["target"]) / "brightness"
    backend = "sysfs"
    try:
        fd = os.open(path, os.O_WRONLY | os.O_TRUNC)
    except PermissionError:
        current = backlight(root)
        if current["target"] != before["target"] or current.get("maximum") != limit:
            return _failed(current, _CHANGE)
        # Debian's brightnessctl can require a writable sysfs node. logind's
        # SetBrightness instead authorizes the caller's active local session
        # and selected device/seat without changing permissions or groups.
        backend = "logind"
        rc, _ = runner(["busctl", "--system", "call", "org.freedesktop.login1",
                        "/org/freedesktop/login1/session/auto", "org.freedesktop.login1.Session",
                        "SetBrightness", "ssu", "backlight", before["device"], str(raw)])
        if rc == 127:
            # No busctl binary means no request was issued. Retain support
            # for an existing explicitly authorized brightnessctl installation.
            current = backlight(root)
            if current["target"] != before["target"] or current.get("maximum") != limit:
                return _failed(current, _CHANGE)
            backend = "brightnessctl"
            rc, _ = runner(["brightnessctl", "--class=backlight",
                            "--device=" + before["device"], "set", str(raw)])
        if rc:
            reason = ("活动桌面会话的背光控制请求未成功，请检查设备状态或重新登录后重试。"
                      if backend == "logind" else "背光写入失败，请检查设备权限。")
            return _failed(dict(backlight(root), backend=backend), reason)
    except OSError:
        return _failed(backlight(root), "背光接口不可用，请检查内屏连接。")
    else:
        try:
            with os.fdopen(fd, "w") as stream:
                stream.write(str(raw))
        except OSError:
            # The driver may have received the value even if close failed.
            return _failed(backlight(root), "写入背光失败，请检查设备状态。")
    for delay in (0, .04, .1):
        if delay:
            time.sleep(delay)
        after = dict(backlight(root), backend=backend)
        if after["target"] != before["target"] or after["maximum"] != limit:
            return _failed(after, _CHANGE)
        if after["raw"] == raw and after["requested_raw"] == raw:
            return after
    return _failed(after, "背光读回不一致，请求 %d%%，实际 %d%%。" % (value, after["level"]))


def _device_description(name, description, properties):
    """Keep a plain text model for the tooltip. Never expose a hardware address."""
    for label in (description, properties.get("node.description"),
                  properties.get("device.description"), properties.get("device.product.name")):
        if not isinstance(label, str):
            continue
        label = " ".join(re.sub(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]", " ", label).split())
        if (label.casefold() in {"", "(null)", "null", "none", "n/a", "unknown", "(unknown)", "undefined"}
                or label == name or label.isdecimal()
                or re.match(r"(?:alsa_output|bluez_(?:output|sink))\.", label, re.I)
                or re.search(r"(?:[0-9a-fA-F]{2}[:_-]){5}[0-9a-fA-F]{2}", label)):
            continue
        return label if len(label) <= 192 else label[:191] + "…"
    return ""


def _output_label(name, port, model):
    route = (name + " " + port).casefold()
    headphones = any(part in route for part in ("headphone", "headset", "earphone"))
    # PCI controllers often have a description longer than the entire tile.
    # Prefer the active connector. Keep actual speaker and headset names.
    technical = (len(model) > 21 or re.search(
        r"audio controller|high definition audio|analog stereo|digital stereo|"
        r"built[- ]in audio|generic audio|^hw:|^HDA |^[0-9A-F]{4,}(?:/| )", model, re.I))
    if model and not technical:
        return ("耳机 · " if headphones and "耳机" not in model else "") + model
    if headphones:
        return "耳机"
    if "speaker" in port.casefold():
        return "扬声器"
    if "lineout" in route or "line-out" in route:
        return "线路输出"
    if "hdmi" in route:
        return "HDMI 音频"
    if "displayport" in route:
        return "DP 音频"
    if "bluez" in route or "bluetooth" in route:
        return "蓝牙音频"
    if "usb" in route:
        return "USB 音频"
    if "iec958" in route or "spdif" in route:
        return "数字音频"
    if "built-in audio" in model.lower():
        return "内置音频"
    if "analog" in route:
        return "模拟音频"
    return "当前输出设备"


def output_name(name, port, description, properties):
    return _output_label(name, port, _device_description(name, description, properties))


def _pulse(runner, name):
    rc, text = runner(["pactl", "--format=json", "list", "sinks"])
    if rc:
        return None
    try:
        sink = next(s for s in json.loads(text) if s.get("name") == name)
        index = int(sink["index"])
        muted = sink["mute"]
        values = [int(c["value_percent"].strip().strip("%")) for c in sink["volume"].values()]
        if index < 0 or not isinstance(muted, bool) or not values or min(values) < 0:
            return None
        port = sink.get("active_port") or ""
        if isinstance(port, dict):
            port = port.get("name") or ""
        properties = sink.get("properties") or {}
        description = _device_description(name, sink.get("description"), properties)
        serial = properties.get("object.serial", "")
        return _state(backend="pactl", device=str(index), sink=name, port=port,
                      target=f"pulse:{index}:{serial}:{name}:{port}", description=description,
                      label=_output_label(name, port, description),
                      level=max(values), muted=muted)
    except (ValueError, KeyError, TypeError, AttributeError, StopIteration):
        return None


def _pipewire(runner):
    rc, text = runner(["wpctl", "inspect", "@DEFAULT_AUDIO_SINK@"])
    match = re.search(r"^\s*id\s+(\d+),", text or "")
    if rc or not match:
        return None
    props = dict(re.findall(r'([\w.]+)\s*=\s*"([^"]*)"', text))
    node = match.group(1)
    name = props.get("node.name")
    serial = props.get("object.serial")
    if not name or not serial or name == "auto_null":
        return None
    rc, text = runner(["wpctl", "get-volume", node])
    match = re.fullmatch(r"\s*Volume:\s*(\d+(?:\.\d+)?)\s*(\[MUTED\])?\s*", text or "")
    if rc or not match:
        return None
    description = _device_description(name, props.get("node.description"), props)
    return _state(backend="wpctl", device=node, sink=name, port="", description=description,
                  target=f"pw:{node}:{serial}:{name}", label=_output_label(name, "", description),
                  level=round(float(match.group(1)) * 100), muted=bool(match.group(2)))


def volume(runner):
    rc, text = runner(["pactl", "get-default-sink"])
    if not rc and text.strip():
        name = text.strip()
        if name == "auto_null":
            return _state("未连接音频输出设备。")
        return _pulse(runner, name) or _state("无法确认默认输出的音量和静音状态。")
    return _pipewire(runner) or _state("无法读取音频输出，请检查 pactl 或 wpctl 音频服务。")


def _sound_write(before, value, mute, runner):
    state = before
    pulse = state["backend"] == "pactl"
    for action, desired in (("volume", value), ("mute", mute)):
        if desired is None or desired == state["level" if action == "volume" else "muted"]:
            continue
        verb = ("set-sink-" if pulse else "set-") + action
        argument = f"{desired}%" if action == "volume" else str(int(desired))
        rc, _ = runner([before["backend"], verb, before["device"], argument])
        state = volume(runner)
        if not state["available"]:
            return state
        if state["target"] != before["target"]:
            return _failed(state, _CHANGE)
        if rc:
            return _failed(state, "无法调整音量或静音，请检查音频服务。")
        if value is not None and abs(state["level"] - value) > (1 if value else 0):
            return _failed(state, "音量读回不一致，已显示实际值。")
    if mute is not None and state["muted"] != mute:
        return _failed(state, "静音状态未改变。")
    return state


def read_control(name, runner=None, fs_root=BACKLIGHT):
    if name == "brightness":
        return backlight(fs_root)
    if name == "volume":
        return volume(runner or run)
    raise ValueError(name)


def write_control(name, number, runner=None, expected=None, *, toggle=False, delta=None,
                  muted=None, fs_root=BACKLIGHT):
    runner = runner or run
    with _LOCKS[name]:
        before = read_control(name, runner, fs_root)
        if not before["ok"]:
            return before
        if expected is not None and expected != before["target"]:
            return _failed(before, _CHANGE)
        if delta is not None:
            if name == "brightness":
                delta = (1 if delta > 0 else -1) * max(abs(delta), round(100 / before["maximum"]))
            number = before["level"] + delta
        if number is not None:
            number = min(100, max(before["minimum"], int(number)))
        if name == "brightness":
            return _light_write(before, number, runner, fs_root)
        if toggle:
            muted = not before["muted"]
        elif number and muted is None:
            muted = False
        return _sound_write(before, number, muted, runner)


def _external_ports(root):
    for entry in sorted(Path(root).glob("card*-*")):
        if (_panel_name(entry.name) or _text(entry / "status") != "connected"
                or not re.match(r"card\d+-(HDMI|DP|DVI|VGA|USB|DisplayPort)", entry.name)):
            continue
        try:
            edid = (entry / "edid").read_bytes()
        except OSError:
            edid = b""
        try:
            bus = (entry / "ddc").resolve(strict=True).name
        except (OSError, RuntimeError):
            bus = ""
        number = re.fullmatch(r"i2c-(\d+)", bus)
        yield {"label": entry.name.split("-", 1)[1], "bus": number.group(1) if number else "",
               "target": f"{entry.name}:{bus}:" + hashlib.sha256(edid).hexdigest()}


def external_ports(root=DRM):
    """Read kernel connector metadata only. Never issue a DDC query at startup."""
    return list(_external_ports(root))


def _ddc_read(port, runner, root):
    if port not in external_ports(root):
        return _state("外接屏已切换，请刷新。")
    if not port["bus"]:
        return _state("未找到 DDC/CI 接口，请使用显示器实体键。")
    rc, text = runner(["ddcutil", "--bus", port["bus"], "--terse", "getvcp", "10"])
    match = re.search(r"^VCP\s+(?:0x)?10\s+C\s+(\d+)\s+(\d+)\s*$", text, re.M)
    if rc == 127:
        return _state("未安装 ddcutil，请使用显示器实体键。")
    if re.search(r"permission denied|not permitted|access denied", text, re.I):
        return _state("没有 DDC/CI 访问权限，请使用显示器实体键。")
    if rc or not match or not 0 <= int(match[1]) <= int(match[2]) or int(match[2]) == 0:
        return _state("无法读取亮度，请开启 DDC/CI 或使用显示器实体键。")
    if port not in external_ports(root):
        return _state(_CHANGE)
    raw, limit = int(match[1]), int(match[2])
    return _state(label="DDC/CI · " + port["label"], target=port["target"],
                  raw=raw, maximum=limit, level=round(raw * 100 / limit), minimum=MIN_LIGHT)


def ddc(port, value=None, runner=run, root=DRM):
    """Use VCP 10 only, after an explicit request for this connector."""
    with _LOCKS["ddc"]:
        state = _ddc_read(port, runner, root)
        if not state["ok"] or value is None:
            return state
        requested = min(100, max(MIN_LIGHT, int(value)))
        raw = max(1, round(requested * state["maximum"] / 100))
        if state["raw"] == raw:
            return state
        rc, _ = runner(["ddcutil", "--bus", port["bus"], "setvcp", "10", str(raw)])
        after = _ddc_read(port, runner, root)
        if after["ok"] and (rc or raw != after["raw"]):
            return _failed(after, "显示器未确认亮度，请使用实体键。")
        return after


def _xrandr_levels(text):
    records = []
    for block in re.split(r"(?=^\S+ connected )", text, flags=re.M):
        head = re.match(r"([\w.-]+) connected (?:primary )?\d+x\d+[+-]\d+[+-]\d+", block)
        if not head:
            continue
        block = re.split(r"^\S+ disconnected", block, flags=re.M)[0]
        brightness = re.search(r"^\s*Brightness:\s*(\d+(?:\.\d+)?)", block, re.M)
        crtc = re.search(r"^\s*CRTC:\s*(\d+)", block, re.M)
        if brightness and crtc:
            records.append((head[1], crtc[1], round(float(brightness[1]) * 100)))
    return records


def _software_read(port, runner, root):
    ports = external_ports(root)
    if port not in ports:
        return _state("外接屏已切换，请刷新。")
    label = port["label"].replace("HDMI-A-", "HDMI-")
    if sum(p["label"] == port["label"] for p in ports) != 1:
        return _state("存在同名接口，无法单独调暗。")
    rc, text = runner(["xrandr", "--verbose"])
    records = _xrandr_levels(text)
    for output, crtc, level in records:
        if rc or output != label or not 0 <= level <= 100:
            continue
        if sum(item[1] == crtc for item in records) != 1:
            return _state("镜像模式下无法单独调暗。")
        return _state(label="软件调暗 · " + output, target=port["target"], device=output,
                      level=level, minimum=30)
    return _state("此输出无法使用 X11 软件调暗。")


def software(port, value=None, runner=run, root=DRM):
    """One output, session only. 100% removes the XRandR brightness multiplier."""
    with _LOCKS["software"]:
        state = _software_read(port, runner, root)
        if not state["ok"] or value is None:
            return state
        requested = min(100, max(30, int(value)))
        if requested == state["level"]:
            return state
        rc, _ = runner(["xrandr", "--output", state["device"], "--brightness",
                        "%.2f" % (requested / 100)])
        after = _software_read(port, runner, root)
        if after["ok"] and (rc or abs(after["level"] - requested) > 1):
            return _failed(after, "软件调暗未生效，已显示实际值。")
        return after


class AudioRoutes:
    """Watch for a speaker level copied to headphones on a jack change.

    Most servers restore per-route levels themselves. Never raise a volume,
    touch mute, or replace a different saved device level. A backend exposing
    neither a route nor a sink identity is left alone.
    """

    def __init__(self, runner=run, report=None, route_changed=None):
        self.runner = runner
        self.report = report
        self.route_changed = route_changed
        self.last_target = None
        self.previous = None
        self.saved = {}
        self.stopped = threading.Event()
        self.process = None

    @staticmethod
    def _headphones(key):
        return any(part in " ".join(key).lower() for part in
                   ("headphone", "headset", "bluez", "bluetooth", "earphone"))

    def observe(self):
        with _LOCKS["volume"]:
            state = volume(self.runner)
            if not state["ok"] or self.stopped.is_set():
                self.previous = None
                return
            route = (state["sink"], state["port"])
            level = state["level"]
            notified = False
            if self.previous and self.previous != route and self._headphones(route):
                last = self.saved[self.previous]
                # Same high setting on both sides of a route transition. Keep a
                # known headphone level, or use a conservative initial setting.
                if level > 50 and level == last and self.saved.get(route) != level:
                    lower = self.saved.get(route, 35)
                    if lower < level:
                        confirmed = volume(self.runner)
                        if (confirmed["target"] != state["target"] or confirmed["level"] != level
                                or self.stopped.is_set()):
                            return
                        state = _sound_write(confirmed, lower, None, self.runner)
                        if self.report:
                            self.report(state)
                            notified = True
                        if not state["ok"]:
                            self.previous = None
                            return
                        level = state["level"]
            self.saved[route] = level
            self.previous = route
            # Moving between two outputs at the same level is invisible in
            # the tray percentage. Refresh the open panel without an OSD.
            if (self.last_target is not None and self.last_target != state["target"]
                    and self.route_changed and not self.stopped.is_set() and not notified):
                self.route_changed(state)
            self.last_target = state["target"]

    def start(self):
        threading.Thread(target=self._listen, daemon=True, name="ming-audio-routes").start()

    def _listen(self):
        while not self.stopped.is_set():
            try:
                with subprocess.Popen(["pactl", "subscribe"], stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL,
                                      env={**os.environ, "LC_ALL": "C"}) as process:
                    self.process = process
                    try:
                        if self.stopped.is_set():
                            return
                        self.previous = None
                        self.observe()
                        pending = b""
                        while not self.stopped.is_set():
                            data = os.read(process.stdout.fileno(), 65536)
                            if not data:
                                break
                            events, _, pending = (pending + data).rpartition(b"\n")
                            if re.search(rb" on (sink|card|server) #", events):
                                self.observe()
                    finally:
                        process.terminate()
                        self.process = None
            except FileNotFoundError:
                return
            except (OSError, subprocess.SubprocessError):
                pass
            # PipeWire can restart or appear after the desktop on a cold boot.
            self.stopped.wait(4)

    def stop(self):
        self.stopped.set()
        process = self.process
        if process:
            process.terminate()
