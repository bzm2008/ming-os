# 职责：顶栏状态区的**数据采集层** —— 读 /sys、跑 pactl/wpctl、问 Session1，
#       并把结果整理成 status_model 认识的"原始事实"字典。
#       **本层不做任何显示判断**（图标/文案/颜色/置灰全在 status_model.py），
#       **也不碰 GTK**（渲染在 panel.py）。
# 契约：docs/design/ming-desktop-dbus-api.md
#         §0.1 总线名 os.ming.Session / 路径 /os/ming/Session / 接口 os.ming.Session1
#         §0.5 token 一次性凭证（Logout/Reboot/Shutdown 需要）
#         §2.1-§2.5 五个动作的方法名
#       desktop/session/TOKEN-DESIGN.md（token 文件格式/权限/过期）
# 状态：M3 第 3 步（采集层）。三源在 macOS 上全部不可用 —— 这正是要测的降级路径。
# 负责人：ming-shell（桌面外壳）
#
# --- 铁律：采集失败必须降级成"未知"，绝不许抛 ---
#
# 顶栏是常驻表面，采集层崩一次就等于整个外壳崩（用户连时钟都没了）。
# 所以每个 read_* 都返回**字典**而不是抛异常：
#   成功 → {"kind": "wired", ...}
#   失败 → {"kind": "unknown", "reason": "读 /sys/class/net 失败：…"}
# reason 一路带到 tooltip 与日志（小白看"未知"，排障看 reason）。
#
# --- 三条数据源各自的真实可用性（实测，见交付说明）---
#
#   网络：/sys/class/net + /proc/net/wireless（**不依赖 NetworkManager**）
#         —— 只读 sysfs 的 operstate，不需要 D-Bus、不需要 nmcli、不需要 root。
#         信号强度取自 /proc/net/wireless 的 link quality（0-70 → 百分比）。
#   音量：pactl（PulseAudio/PipeWire 的 pulse 兼容层）→ 退 wpctl（纯 PipeWire）
#         —— 两者都没有就显示"未知"。
#   电池：/sys/class/power_supply/*/type == "Battery" → capacity + status
#         —— 台式机没有该目录 = 无电池 = 隐藏（契约 §2.2 show_battery 语义）。
#   动作：由 ming-session 父进程提供 Session1 本地 IPC，保留独立的 D-Bus 适配器
#         —— 契约 §2 第 246 行：本接口是唯一允许发起会话终止动作的入口。
#
# --- 轮询频率（"不要轮询狂转"）---
#
#   网络 / 音量：2000 ms（≥2s，任务书下限）
#   电池：30000 ms（≥30s）
# 网络与音量**本可以**用 D-Bus 信号（NetworkManager 的
# PropertiesChanged / PulseAudio 的 Sink 事件），但那样要多两条连接 + 两条
# 重连路径，收益只有"更实时"。这里选择低频轮询，代价可控（每次只读几个小文件
# 或一次 pactl），并且 panel 侧"状态没变就不碰控件"（status_model.changed_slots）
# 把重绘降到 0。想升级成信号推送时，只需替换本模块的 read_* 实现。
import os
import stat
import subprocess
import xml.etree.ElementTree as ElementTree

from . import status_model
from .session27 import NativeSessionClient

# 轮询间隔（毫秒）。改小之前请先读文件头"轮询频率"一节。
NETWORK_POLL_MS = 2000
VOLUME_POLL_MS = 2000
BATTERY_POLL_MS = 30000
# 会话探测（get_status）比网络慢一档：它是一次本地 IPC 往返，
# 10 s 足够让"会话服务刚起来/刚挂掉"在菜单上及时反映出来。
SESSION_POLL_MS = 10000

# 采集命令的超时（毫秒）：pactl 在 broken pipe 上会卡住，绝不能拖住主循环。
COMMAND_TIMEOUT_MS = 800

# 契约 §0.1 冻结的三元组。
SESSION_BUS_NAME = "os.ming.Session"
SESSION_OBJECT_PATH = "/os/ming/Session"
SESSION_INTERFACE = "os.ming.Session1"

# login1（契约 §7.2：CanSuspend/CanHibernate 只用来决定**按钮是否可用**，
# 实际动作仍走 Session1 —— §2 第 247 行"唯一允许发起会话终止动作的入口"）。
LOGIN1_BUS_NAME = "org.freedesktop.login1"
LOGIN1_OBJECT_PATH = "/org/freedesktop/login1"
LOGIN1_INTERFACE = "org.freedesktop.login1.Manager"

# token 目录（TOKEN-DESIGN §2）：$XDG_RUNTIME_DIR/ming/tokens/<uuid>
TOKEN_DIR_NAME = "ming"
TOKEN_SUBDIR = "tokens"
TOKEN_TTL_S = 60                     # TOKEN-DESIGN §3：60 s 过期（服务侧校验）

SYS_CLASS_NET = "/sys/class/net"
SYS_CLASS_POWER_SUPPLY = "/sys/class/power_supply"
PROC_NET_WIRELESS = "/proc/net/wireless"


# ---------------------------------------------------------------------------
# 文件系统抽象（唯一目的：让 macOS 上能用假 FS 测 /sys 解析）
# ---------------------------------------------------------------------------
class RealFS:
    """真实文件系统。所有方法都可能抛 OSError —— 调用方负责兜。"""

    def listdir(self, path):
        return os.listdir(path)

    def read_text(self, path):
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            return handle.read()

    def exists(self, path):
        return os.path.exists(path)


# ---------------------------------------------------------------------------
# 网络（sysfs）
# ---------------------------------------------------------------------------
def _operstate(fs, root, name):
    try:
        return fs.read_text(os.path.join(root, name, "operstate")).strip()
    except OSError:
        return ""


def _is_wireless(fs, root, name):
    """无线判定：名字前缀 wl / 有 wireless 子目录 / 有 phy80211 子目录。

    三条都查，因为不同内核/驱动暴露的痕迹不同（mac80211 驱动给 phy80211，
    老 wext 驱动给 wireless）。名字前缀是最后兜底 —— 系统命名规则里
    wl* 就是无线。
    """
    if name.startswith("wl"):
        return True
    base = os.path.join(root, name)
    for marker in ("wireless", "phy80211"):
        try:
            if fs.exists(os.path.join(base, marker)):
                return True
        except OSError:
            continue
    return False


def parse_wireless_quality(text):
    """/proc/net/wireless → {iface: 百分比 0-100}。

    格式（前两行是表头）：
      Inter-| sta-|   Quality        |   Discarded packets ...
       face | tus | link level noise |  nwid  crypt   frag  retry   misc
        wlan0: 0000   54.  -56.  -256        0      0      0      0      0
    冒号后第 1 列是 status（`0000`），第 2 列才是 link quality —— 多数驱动上
    它是 0-70 的"信噪比刻度"，这里按 70 归一到百分比（≥70 记 100）。
    解析不出来的接口**不出现**在结果里（→ 强度未知，**不是** 0）。
    """
    result = {}
    lines = (text or "").splitlines()
    for line in lines[2:]:
        line = line.strip()
        if not line or ":" not in line:
            continue
        name, _, rest = line.partition(":")
        fields = rest.split()
        if len(fields) < 2:
            continue
        try:
            quality = float(fields[1].rstrip("."))
        except (TypeError, ValueError):
            continue
        percent = int(round(max(0.0, min(70.0, quality)) / 70.0 * 100.0))
        result[name.strip()] = max(0, min(100, percent))
    return result


def read_network(fs=None, net_root=SYS_CLASS_NET,
                 wireless_path=PROC_NET_WIRELESS):
    """读网络状态 → status_model.network_view 认识的字典。

    返回 kind ∈ {wired, wireless, disconnected, unknown}。
    任何异常 → kind=unknown + reason（**不猜**"大概有线吧"）。
    """
    fs = fs or RealFS()
    try:
        names = [n for n in fs.listdir(net_root) if n != "lo"]
    except OSError as exc:
        return {"kind": status_model.NETWORK_UNKNOWN,
                "reason": "读 %s 失败：%s" % (net_root, exc)}

    quality = {}
    try:
        quality = parse_wireless_quality(fs.read_text(wireless_path))
    except OSError:
        quality = {}                      # 没有该文件 = 强度未知，不算错误

    wired_up, wireless_up = [], []
    for name in names:
        state = _operstate(fs, net_root, name)
        if state != "up":
            continue
        if _is_wireless(fs, net_root, name):
            wireless_up.append(name)
        else:
            wired_up.append(name)

    if wired_up:
        return {"kind": status_model.NETWORK_WIRED, "iface": wired_up[0]}
    if wireless_up:
        iface = wireless_up[0]
        return {"kind": status_model.NETWORK_WIRELESS, "iface": iface,
                "strength": quality.get(iface)}
    return {"kind": status_model.NETWORK_DISCONNECTED}


# ---------------------------------------------------------------------------
# 音量（pactl → wpctl）
# ---------------------------------------------------------------------------
def _run_command(argv):
    """跑一条命令 → (returncode, stdout)。超时/找不到命令都按失败返回。"""
    try:
        completed = subprocess.run(
            argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=max(0.05, COMMAND_TIMEOUT_MS / 1000.0))
    except (OSError, subprocess.SubprocessError):
        return -1, ""
    return completed.returncode, completed.stdout.decode("utf-8", "replace")


def parse_pactl_percent(text):
    """pactl get-sink-volume 输出 → 第一个百分比整数；解析不出返回 None。

    样例：`Volume: front-left: 32768 /  50% / -18.06 dB,   front-right: ...`
    """
    marker = "%"
    index = (text or "").find(marker)
    while index > 0:
        start = index - 1
        while start >= 0 and text[start].isdigit():
            start -= 1
        digits = text[start + 1:index].strip()
        if digits:
            try:
                return int(digits)
            except ValueError:
                pass
        index = text.find(marker, index + 1)
    return None


def parse_pactl_mute(text):
    """`Mute: yes|no` → True/False；解析不出返回 None。"""
    lowered = (text or "").strip().lower()
    if "yes" in lowered:
        return True
    if "no" in lowered:
        return False
    return None


def parse_wpctl(text):
    """`wpctl get-volume` 输出 → (level, muted) 或 (None, None)。

    样例：`Volume: 0.50` / `Volume: 1.00 [MUTED]`
    """
    text = (text or "").strip()
    if not text.lower().startswith("volume:"):
        return None, None
    rest = text.split(":", 1)[1].strip()
    muted = "[MUTED]" in rest.upper()
    number = rest.replace("[MUTED]", "").strip().split()
    if not number:
        return None, None
    try:
        value = float(number[0])
    except ValueError:
        return None, None
    return int(round(value * 100.0)), muted


def read_volume(runner=None):
    """读默认 sink 的音量 → {"available", "level", "muted"} / {"available": False}。

    先 pactl（PipeWire 与 PulseAudio 都提供它），失败再 wpctl（纯 PipeWire）。
    两条都失败 → available=False（显示"未知"，**不显示 0%**：0% 会让用户以为
    自己被静音了，从而去点一个本来就正常的图标）。
    """
    runner = runner or _run_command
    reasons = []

    rc, out = runner(["pactl", "get-sink-mute", "@DEFAULT_SINK@"])
    rc2, out2 = runner(["pactl", "get-sink-volume", "@DEFAULT_SINK@"])
    if rc == 0 and rc2 == 0:
        level = parse_pactl_percent(out2)
        muted = parse_pactl_mute(out)
        if level is not None and muted is not None:
            return {"available": True, "level": level, "muted": muted}
        reasons.append("pactl 输出无法解析")
    else:
        reasons.append("pactl 不可用（rc=%d/%d）" % (rc, rc2))

    rc3, out3 = runner(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"])
    if rc3 == 0:
        level, muted = parse_wpctl(out3)
        if level is not None and muted is not None:
            return {"available": True, "level": level, "muted": muted}
        reasons.append("wpctl 输出无法解析")
    else:
        reasons.append("wpctl 不可用（rc=%d）" % rc3)
    return {"available": False, "reason": "；".join(reasons)}


#: 音量写命令的超时（毫秒）。与采集同口径：pactl 在 broken pipe 上会卡住。
VOLUME_WRITE_TIMEOUT_MS = 1500


def set_volume(percent, runner=None, muted=None):
    """把默认 sink 的音量设成 `percent`（0–100）。返回 (ok, detail)。

    **为什么要写这块**：M7 之前音量只能读不能写 —— 顶栏显示音量，
    但按音量键什么都不发生（WM 没 grab XF86，shell 也没写任何东西）。
    OSD 的实现必须有"真的改了音量"这一步，否则又是"显示成功但没做事"。

    `muted is not None` 时顺带设静音状态（取消静音规则：音量 >0 就解静音）。
    """
    runner = runner or _run_command
    try:
        n = int(percent)
    except (TypeError, ValueError):
        return False, "音量不是数字：%r" % (percent,)
    n = 0 if n < 0 else (100 if n > 100 else n)

    if muted is not None:
        rc, out = runner(["pactl", "set-sink-mute", "@DEFAULT_SINK@",
                          "1" if muted else "0"])
        if rc != 0:
            return False, "pactl set-sink-mute 失败（rc=%d）" % rc

    rc, out = runner(["pactl", "set-sink-volume", "@DEFAULT_SINK@", "%d%%" % n])
    if rc == 0:
        return True, "%d%%" % n

    # pactl 不可用 → 退 wpctl（纯 PipeWire）。wpctl 用 0.0–1.0 的小数。
    rc2, _out2 = runner(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@",
                         "%.2f" % (n / 100.0)])
    if rc2 == 0:
        return True, "%d%% via wpctl" % n
    return False, "pactl(rc=%d) 与 wpctl(rc=%d) 都失败" % (rc, rc2)


def set_muted(muted, runner=None):
    """设置默认 sink 的静音状态。返回 (ok, detail)。"""
    runner = runner or _run_command
    rc, _out = runner(["pactl", "set-sink-mute", "@DEFAULT_SINK@",
                       "1" if muted else "0"])
    if rc == 0:
        return True, "muted=%r" % bool(muted)
    rc2, _out2 = runner(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@",
                         "1" if muted else "0"])
    if rc2 == 0:
        return True, "muted=%r via wpctl" % bool(muted)
    return False, "pactl(rc=%d) 与 wpctl(rc=%d) 都失败" % (rc, rc2)


#: 亮度写路径：先试 sysfs（需要 root 或 video 组），再试 brightnessctl。
BRIGHTNESS_SYSFS = "/sys/class/backlight"


def read_brightness_percent(fs_root=BRIGHTNESS_SYSFS):
    """读背光百分比 → int 或 None（无背光设备返回 None）。

    **为什么口径是百分比而不是原始值**：不同机器的 max_brightness 差很多
    （937 / 1200 / 15000…），契约 §1.6 的 `brightness` kind 是 0–100。
    """
    import os as _os
    try:
        entries = sorted(_os.listdir(fs_root))
    except OSError:
        return None
    for name in entries:
        base = _os.path.join(fs_root, name)
        try:
            with open(_os.path.join(base, "max_brightness")) as fp:
                mx = int(fp.read().strip())
            with open(_os.path.join(base, "brightness")) as fp:
                cur = int(fp.read().strip())
        except (OSError, ValueError):
            continue
        if mx <= 0:
            continue
        pct = int(round(cur * 100.0 / mx))
        return max(0, min(100, pct))
    return None


def set_brightness_percent(percent, runner=None, fs_root=BRIGHTNESS_SYSFS):
    """把背光设成 `percent`（0–100）。返回 (ok, detail)。

    **写失败是常态**（sysfs 通常要 root）：所以退化到 `brightnessctl`，
    再失败就如实返回 False —— **不要假装调成了**。
    """
    import os as _os
    try:
        n = int(percent)
    except (TypeError, ValueError):
        return False, "亮度不是数字：%r" % (percent,)
    n = 0 if n < 0 else (100 if n > 100 else n)

    errors = []
    try:
        for name in sorted(_os.listdir(fs_root)):
            base = _os.path.join(fs_root, name)
            try:
                with open(_os.path.join(base, "max_brightness")) as fp:
                    mx = int(fp.read().strip())
            except (OSError, ValueError):
                continue
            if mx <= 0:
                continue
            raw = int(round(mx * n / 100.0))
            try:
                with open(_os.path.join(base, "brightness"), "w") as fp:
                    fp.write("%d\n" % raw)
                return True, "sysfs %d%%" % n
            except OSError as exc:
                errors.append("sysfs: %s" % exc)
    except OSError as exc:
        errors.append("listdir: %s" % exc)

    runner = runner or _run_command
    rc, _out = runner(["brightnessctl", "set", "%d%%" % n])
    if rc == 0:
        return True, "brightnessctl %d%%" % n
    errors.append("brightnessctl rc=%d" % rc)
    return False, "；".join(errors)


# ---------------------------------------------------------------------------
# 电池（sysfs）
# ---------------------------------------------------------------------------
def parse_battery_status(text):
    """sysfs 的 status → status_model 的电池状态枚举。"""
    value = (text or "").strip().lower()
    if value == "charging":
        return status_model.BATTERY_CHARGING
    if value in ("discharging", "not charging"):
        return status_model.BATTERY_DISCHARGING
    if value == "full":
        return status_model.BATTERY_FULL
    return status_model.BATTERY_UNKNOWN


def read_battery(fs=None, root=SYS_CLASS_POWER_SUPPLY):
    """读电池 → {"present", "percent", "state"} / {"present": False, "reason"}。

    台式机没有 /sys/class/power_supply/BAT* → present=False → 状态区隐藏电池
    （契约 §2.2：show_battery=true 时"无电池自动隐藏"）。
    多电池（少数笔记本）取**第一个能读出容量**的 —— 顶栏只显示一个数字，
    显示"最低的那块"反而更容易让人误判，这里保持"主电池"语义。
    """
    fs = fs or RealFS()
    try:
        entries = fs.listdir(root)
    except OSError as exc:
        return {"present": False, "reason": "读 %s 失败：%s" % (root, exc)}

    found_reason = ""
    for name in sorted(entries):
        base = os.path.join(root, name)
        try:
            kind = fs.read_text(os.path.join(base, "type")).strip().lower()
        except OSError:
            continue
        if kind != "battery":
            continue
        percent = None
        try:
            percent = int(fs.read_text(os.path.join(base, "capacity")).strip())
        except (OSError, ValueError) as exc:
            found_reason = "读 %s/capacity 失败：%s" % (base, exc)
        state = status_model.BATTERY_UNKNOWN
        try:
            state = parse_battery_status(
                fs.read_text(os.path.join(base, "status")))
        except OSError:
            state = status_model.BATTERY_UNKNOWN
        return {"present": True, "percent": percent, "state": state,
                "reason": found_reason}
    return {"present": False,
            "reason": found_reason or "没有电池（%s 里没有 type=Battery）" % root}


# ---------------------------------------------------------------------------
# token 一次性凭证（契约 §0.5 + TOKEN-DESIGN）
# ---------------------------------------------------------------------------
def tokens_dir(runtime_dir=None):
    """token 目录：$XDG_RUNTIME_DIR/ming/tokens（真机 = /run/user/<uid>/…）。"""
    base = runtime_dir or os.environ.get("XDG_RUNTIME_DIR")
    if not base:
        base = "/run/user/%d" % os.getuid()
    return os.path.join(base, TOKEN_DIR_NAME, TOKEN_SUBDIR)


def new_token_text():
    """生成 UUID v4 文本（用 os.urandom = CSPRNG，TOKEN-DESIGN §2 要求）。"""
    import uuid as uuid_module
    return str(uuid_module.UUID(bytes=os.urandom(16), version=4))


def issue_token(directory=None, token_text=None):
    """签发一次性 token 文件 → (token, 说明)。失败返回 (None, 原因)。

    TOKEN-DESIGN §2 的硬要求：目录 0700、文件 0600、`O_CREAT|O_EXCL|O_NOFOLLOW`
    （O_EXCL 防攻击者预置文件 = 预知 token）。过期由服务侧按 mtime 判 60 s。
    """
    directory = directory or tokens_dir()
    text = token_text or new_token_text()
    if not text or os.path.basename(text) != text or text in (".", ".."):
        return None, "创建 token 文件失败"
    try:
        try:
            os.mkdir(directory, mode=0o700)
        except FileExistsError:
            pass
        directory_fd = os.open(directory, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return None, "建 token 目录失败"
    try:
        info = os.fstat(directory_fd)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            return None, "确认凭证目录权限异常"
        with os.scandir(directory_fd) as entries:
            if any(i >= 256 for i, _ in enumerate(entries, 1)):
                return None, "确认凭证数量已达上限"
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW
        fd = os.open(text, flags, 0o600, dir_fd=directory_fd)
        try:
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
    except OSError:
        return None, "创建 token 文件失败"
    finally:
        os.close(directory_fd)
    return text, "token 已签发"


# ---------------------------------------------------------------------------
# login1 能力查询（契约 §7.2 第 807 行：只用于决定按钮是否可用）
# ---------------------------------------------------------------------------
class Login1Client:
    """问 logind "这台机器能不能挂起/休眠"。

    契约 §2.5 第 308 行的前置条件写着："必须检查 `login1.CanSuspend()`，
    返回 `"no"` 时 `NotSupported`"；§7.2 第 807 行进一步规定
    `CanSuspend()/CanHibernate()` "决定 UI 上按钮是否可用"（返回
    `"yes"/"no"/"challenge"/"na"`）。所以 SHELL 侧把 "no" 当作"置灰"依据。

    ⚠ 只**查询**，绝不在这里发起动作：动作一律走 Session1（§2 第 247 行）。
    任何失败 → None（未知）→ **不**置灰（宁可让用户点一下拿到服务端的明确
    错误，也不要因为查询失败把功能藏起来）。
    """

    def __init__(self, gio=None, connection=None, timeout_ms=COMMAND_TIMEOUT_MS):
        self._gio = gio
        self._connection = connection
        self.timeout_ms = int(timeout_ms)

    def _modules(self):
        if self._gio is not None:
            return self._gio
        try:
            from gi.repository import Gio, GLib   # noqa: WPS433 - 延迟导入
        except Exception:                        # noqa: BLE001
            return None, None
        self._gio = (Gio, GLib)
        return self._gio

    def _conn(self):
        if self._connection is not None:
            return self._connection, ""
        gio, _glib = self._modules()
        if gio is None:
            return None, "没有 D-Bus 绑定（gi 不可用）"
        try:
            return gio.bus_get_sync(gio.BusType.SYSTEM, None), ""
        except Exception as exc:                 # noqa: BLE001
            return None, "连接系统总线失败：%s" % exc

    def can(self, name):
        """调 CanSuspend()/CanHibernate() → ("yes"|"no"|"challenge"|"na") / None。"""
        gio, glib = self._modules()
        if gio is None or glib is None:
            return None
        connection, _reason = self._conn()
        if connection is None:
            return None
        try:
            reply = connection.call_sync(
                LOGIN1_BUS_NAME, LOGIN1_OBJECT_PATH, LOGIN1_INTERFACE, name,
                glib.Variant("()"), None, gio.DBusCallFlags.NONE,
                self.timeout_ms, None)
            value = reply.unpack()[0]
        except Exception:                        # noqa: BLE001
            return None
        return str(value) if value is not None else None

    def capabilities(self):
        """→ {"can_suspend", "can_hibernate", "reason"}（未知一律 None）。"""
        can_suspend = self.can("CanSuspend")
        can_hibernate = self.can("CanHibernate")
        reason = ""
        if can_suspend is None and can_hibernate is None:
            reason = "查不到 logind 的电源能力（按未知处理，不置灰）"
        return {"can_suspend": can_suspend, "can_hibernate": can_hibernate,
                "reason": reason}


# ---------------------------------------------------------------------------
# Session1 客户端（Gio D-Bus）
# ---------------------------------------------------------------------------
class SessionClient:
    """`os.ming.Session1` 的最小客户端：探测 + 调方法。

    契约 §0.1：总线名 `os.ming.Session`、路径 `/os/ming/Session`、
    接口 `os.ming.Session1`。**任何失败都返回 (False, 原因)**，不抛：
    菜单项要能显示"为什么不能点"。

    gio / connection 都可注入（单测用假 Gio 与假 connection，不需要真总线）。
    """

    def __init__(self, gio=None, connection=None, timeout_ms=COMMAND_TIMEOUT_MS,
                 bus_name=SESSION_BUS_NAME, object_path=SESSION_OBJECT_PATH,
                 interface=SESSION_INTERFACE):
        self._gio = gio
        self._connection = connection
        self.timeout_ms = int(timeout_ms)
        self.bus_name = bus_name
        self.object_path = object_path
        self.interface = interface

    # -- 内部 ---------------------------------------------------------
    def _modules(self):
        """(Gio, GLib)；拿不到返回 (None, None)（没有 gi 的机器）。"""
        if self._gio is not None:
            return self._gio
        try:
            from gi.repository import Gio, GLib   # noqa: WPS433 - 延迟导入
        except Exception:                        # noqa: BLE001
            return None, None
        self._gio = (Gio, GLib)
        return self._gio

    def _conn(self):
        """(connection, 原因)。connection 拿不到 → (None, 原因)。"""
        if self._connection is not None:
            return self._connection, ""
        gio, _glib = self._modules()
        if gio is None:
            return None, "没有 D-Bus 绑定（gi 不可用）"
        try:
            return gio.bus_get_sync(gio.BusType.SESSION, None), ""
        except Exception as exc:                 # noqa: BLE001
            return None, "连接会话总线失败：%s" % exc

    def _call(self, connection, gio, glib, bus_name, path, interface, method,
              params):
        return connection.call_sync(
            bus_name, path, interface, method, params, None,
            gio.DBusCallFlags.NONE, self.timeout_ms, None)

    # -- 探测 ---------------------------------------------------------
    def probe(self):
        """探测 Session1 → {"reachable", "methods", "reason"}。

        两级判定：
          ① `org.freedesktop.DBus.NameHasOwner(os.ming.Session)` —— 提供者在不在
          ② Introspect 拿方法集 —— 用来判断"这个构建支不支持某个动作"
             （休眠就是靠这条如实置灰的）。内省失败时按契约 §2 的五个方法处理
             （契约是权威，不因为内省失败就把功能全灰掉）。
        """
        gio, glib = self._modules()
        if gio is None or glib is None:
            return {"reachable": False, "methods": [],
                    "reason": "没有 D-Bus 绑定（gi 不可用）"}
        connection, reason = self._conn()
        if connection is None:
            return {"reachable": False, "methods": [], "reason": reason}
        try:
            reply = self._call(
                connection, gio, glib, "org.freedesktop.DBus",
                "/org/freedesktop/DBus", "org.freedesktop.DBus",
                "NameHasOwner", glib.Variant("(s)", (self.bus_name,)))
            owned = bool(reply.unpack()[0])
        except Exception as exc:                 # noqa: BLE001
            return {"reachable": False, "methods": [],
                    "reason": "查询 %s 是否在总线上失败：%s"
                              % (self.bus_name, exc)}
        if not owned:
            return {"reachable": False, "methods": [],
                    "reason": "%s 没有在会话总线上（会话服务未运行）"
                              % self.bus_name}
        methods, detail = self._introspect(connection, gio, glib)
        return {"reachable": True, "methods": methods, "reason": detail}

    def _introspect(self, connection, gio, glib):
        """内省方法集 → (方法名列表, 说明)。失败按契约 §2 处理。"""
        try:
            reply = self._call(
                connection, gio, glib, self.bus_name, self.object_path,
                "org.freedesktop.DBus.Introspectable", "Introspect",
                glib.Variant("()"))
            xml_text = reply.unpack()[0]
            root = ElementTree.fromstring(xml_text)
        except Exception as exc:                 # noqa: BLE001
            return (list(status_model.CONTRACT_SESSION_METHODS),
                    "内省失败（%s），按契约 §2 的方法集处理" % exc)
        methods = []
        for node in root.iter("method"):
            name = node.get("name")
            if name:
                methods.append(name)
        if not methods:
            return (list(status_model.CONTRACT_SESSION_METHODS),
                    "内省没有列出方法，按契约 §2 的方法集处理")
        return methods, "内省到 %d 个方法" % len(methods)

    # -- 调用 ---------------------------------------------------------
    def call(self, method, token=None):
        """调一个 Session1 方法 → (成功?, 说明)。

        token（契约 §0.5）只对 Logout/Reboot/Shutdown 有意义，作为**唯一参数**
        传（`(s)`）；其余方法无参（`()`）。⚠ 契约 §2.2-§2.4 的签名表写的是
        `"" → ""`，与 TOKEN-DESIGN §4"token 作方法参数传给服务"不一致 ——
        本实现按 TOKEN-DESIGN 走，并在交付说明里点名这处契约冲突。
        """
        if not method:
            return False, "空方法名"
        gio, glib = self._modules()
        if gio is None or glib is None:
            return False, "没有 D-Bus 绑定（gi 不可用）"
        connection, reason = self._conn()
        if connection is None:
            return False, reason
        try:
            params = (glib.Variant("(s)", (str(token),))
                      if token else glib.Variant("()"))
            self._call(connection, gio, glib, self.bus_name, self.object_path,
                       self.interface, method, params)
            return True, "%s 已发送" % method
        except Exception as exc:                 # noqa: BLE001
            return False, "%s 调用失败：%s" % (method, exc)


# ---------------------------------------------------------------------------
# 聚合：一次采集 = 四份原始事实 + 一个快照
# ---------------------------------------------------------------------------
class StatusCollector:
    """把三个采集源与 Session1 客户端聚在一起，供 panel 定时调用。

    每个采集都单独 try：音量炸了不影响电池，电池炸了不影响网络。
    """

    def __init__(self, fs=None, runner=None, session=None, show_battery=True,
                 low_pct=status_model.DEFAULT_BATTERY_LOW_PCT,
                 critical_pct=status_model.DEFAULT_BATTERY_CRITICAL_PCT,
                 token_directory=None, login1=None):
        self.fs = fs or RealFS()
        self.runner = runner or _run_command
        self.session = session if session is not None else NativeSessionClient()
        self.login1 = login1 or Login1Client()
        self.show_battery = bool(show_battery)
        self.low_pct = int(low_pct)
        self.critical_pct = int(critical_pct)
        self.token_directory = token_directory
        self._session_raw = {"reachable": False, "methods": [],
                             "reason": "尚未探测"}
        self._battery_raw = {"present": False, "reason": "尚未采集"}
        self._power_raw = {"can_suspend": None, "can_hibernate": None,
                           "reason": "尚未探测"}

    # -- 单项采集（永不抛）-------------------------------------------
    def network(self):
        try:
            return read_network(self.fs)
        except Exception as exc:                 # noqa: BLE001
            return {"kind": status_model.NETWORK_UNKNOWN,
                    "reason": "采集异常：%s" % exc}

    def volume(self):
        try:
            return read_volume(self.runner)
        except Exception as exc:                 # noqa: BLE001
            return {"available": False, "reason": "采集异常：%s" % exc}

    def battery(self):
        try:
            return read_battery(self.fs)
        except Exception as exc:                 # noqa: BLE001
            return {"present": False, "reason": "采集异常：%s" % exc}

    def probe_session(self):
        try:
            self._session_raw = self.session.probe()
        except Exception as exc:                 # noqa: BLE001
            self._session_raw = {"reachable": False, "methods": [],
                                 "reason": "探测异常：%s" % exc}
        return self._session_raw

    def session_state(self):
        return self._session_raw

    def accept_ready_session(self, baseline, reply):
        """Apply a read-only probe only if a newer poll has not replaced it."""
        if (self._session_raw is not baseline or not isinstance(reply, dict)
                or reply.get("reachable") is not True or not isinstance(reply.get("methods"), list)):
            return None
        self._session_raw = dict(reply)
        return status_model.menu_view(self._session_raw, self._battery_raw, low_pct=self.low_pct,
                                      critical_pct=self.critical_pct, power_raw=self._power_raw)

    def probe_power(self):
        """查 logind 的 CanSuspend/CanHibernate（契约 §7.2：只决定按钮可用性）。"""
        try:
            self._power_raw = self.login1.capabilities()
        except Exception as exc:                 # noqa: BLE001
            self._power_raw = {"can_suspend": None, "can_hibernate": None,
                               "reason": "探测异常：%s" % exc}
        return self._power_raw

    def power_state(self):
        return self._power_raw

    # -- 快照 ---------------------------------------------------------
    def snapshot(self, battery_raw=None):
        """采一次 → StatusSnapshot。battery_raw 可传入（电池 30 s 一次，
        网络/音量 2 s 一次，两者节奏不同，由 panel 各自调度后传进来）。"""
        if battery_raw is not None:
            self._battery_raw = battery_raw
        return status_model.build_snapshot(
            self.network(), self.volume(), self._battery_raw,
            self._session_raw, show_battery=self.show_battery,
            low_pct=self.low_pct, critical_pct=self.critical_pct,
            power_raw=self._power_raw)

    # -- 动作分发 -----------------------------------------------------
    def method_for(self, key):
        """菜单 key → Session1 方法名；未知 key 返回 None。"""
        for item_key, _label, method, _destructive in status_model.MENU_ACTIONS:
            if item_key == key:
                return method
        return None

    def dispatch(self, key):
        """执行关机菜单的一项 → (成功?, 说明)。

        · Logout/Reboot/Shutdown：先签 token（契约 §0.5），失败就**不执行**
          （不能"没有凭证也照样关机"）。
        · 其余（Suspend/Lock）：无 token。
        · 本函数**不做置灰判断**：那是 status_model.menu_view 的事，panel 在
          点之前已经按 enabled 拦住了。
        """
        method = self.method_for(key)
        if method is None:
            return False, "未知的菜单动作：%r" % (key,)
        if isinstance(self.session, NativeSessionClient):
            return self.session.dispatch(method, issue_token)
        token = None
        if method in status_model.TOKEN_REQUIRED_METHODS:
            token, detail = issue_token(self.token_directory)
            if token is None:
                return False, "无法生成确认凭证：%s" % detail
        return self.session.call(method, token)


def default_collector(**kwargs):
    """按默认参数构造采集器（panel 用；测试全部注入假件）。"""
    return StatusCollector(**kwargs)
