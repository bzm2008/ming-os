#!/usr/bin/env python3

def _unlink_if_exists(path):
    """Python 3.6 compatible _unlink_if_exists(Path).

    Removes file at path; silently ignores FileNotFoundError.
    Other OSError exceptions (permissions, I/O errors) are propagated.
    """
    try:
        path.unlink()
    except FileNotFoundError:
        pass
"""Typed settings backend for Ming Settings.

Only keys in SETTING_SPECS can reach system configuration commands. The UI never
passes a shell fragment to this process.

本地键（backend="local"）写入契约权威路径 ~/.config/ming/settings.json
（docs/design/ming-desktop-config-schema.md §0.1）。旧版本写入的
~/.config/ming-os/settings.json 由 _migrate_legacy_settings() 迁移过来；
迁移不丢键、不重置用户数据（旧文件重命名为 .migrated，绝不删除）。
"""

import configparser
import fcntl
import json
import os
import pathlib
import re
import shlex
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager


# 契约 §0.1：用户设置权威路径 ~/.config/ming/settings.json（ming-settings 独占写入）。
# 写入以共享锁文件串行化：本文件先锁 <dir>/.settings.lock 再做原子替换，
# 避免两个进程并发"读-改-写"造成 lost update（~/.config 是本地盘，flock 可靠）。
SETTINGS_DIRNAME = ".config/ming"
SETTINGS_FILENAME = "settings.json"
LEGACY_SETTINGS_RELPATH = ".config/ming-os/settings.json"


PROTECTED_AUTOSTART = {
    "ming-phone-desktop.desktop",
    "ming-dock.desktop",
    "ming-plank.desktop",
    "ming-shell-service.desktop",
    "ming-input-method.desktop",
    "picom.desktop",
}


def default_runner(argv, timeout=8):
    try:
        completed = subprocess.run(
            list(argv), stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=timeout, check=False)
        return completed.returncode, completed.stdout.strip(), completed.stderr.strip()
    except Exception as exc:
        return 1, "", str(exc)


def default_spawner(argv):
    return subprocess.Popen(
        list(argv), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)


def parse_bool(value):
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    raise ValueError("需要布尔值")


def _settings_lock(settings_path, operation):
    """Open the lock sibling of settings_path and hold flock(operation).

    The lock file lives next to the settings file (same directory) so the lock
    and the data share one lifecycle. flock serializes writers on local
    filesystems; ~/.config is always local, so the NFS caveat does not apply.
    """
    lock_path = settings_path.parent / (settings_path.name + ".lock")
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.touch(exist_ok=True)
    handle = open(lock_path, "r")
    try:
        fcntl.flock(handle.fileno(), operation)
        yield handle
    finally:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()


# 装饰为 contextmanager（contextlib 只在这里需要）
_settings_lock = contextmanager(_settings_lock)


def _read_settings_file(settings_path):
    try:
        data = json.loads(settings_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def migrate_legacy_settings(home_path=None):
    """把旧路径 ~/.config/ming-os/settings.json 迁移到契约权威路径。

    一次性迁移，幂等且**不重置用户数据**：
      1. 旧文件不存在 → 什么都不做。
      2. 新文件不存在 → 旧内容原样成为新文件（不丢任何键，包括
         backend/契约之外的未知键），然后旧文件**重命名**为
         `settings.json.migrated`（绝不删除，用户可随时找回）。
      3. 新文件已存在（用户已在新路径写过）→ 不合并、不覆盖，
         只把旧文件重命名为 `.migrated` 归档，新文件内容保持权威。
    返回描述动作的字符串（供测试与诊断）。
    """
    home = pathlib.Path(home_path or os.path.expanduser("~"))
    legacy = home / LEGACY_SETTINGS_RELPATH
    try:
        raw = legacy.read_text(encoding="utf-8")
    except FileNotFoundError:
        return "legacy-absent"
    except OSError:
        return "legacy-unreadable"
    try:
        payload = json.loads(raw)
        payload = payload if isinstance(payload, dict) else {}
    except ValueError:
        payload = None

    current = home / SETTINGS_DIRNAME / SETTINGS_FILENAME
    current.parent.mkdir(parents=True, exist_ok=True)
    migrated = legacy.with_name(legacy.name + ".migrated")
    with _settings_lock(current, fcntl.LOCK_EX):
        if payload is not None and not current.exists():
            fd, temporary = tempfile.mkstemp(prefix="settings-", dir=str(current.parent))
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
                    handle.write("\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, current)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
            action = "migrated-content"
        else:
            action = "archived-current-wins" if payload is not None else "archived-unparseable"
        try:
            legacy.rename(migrated)
        except FileNotFoundError:
            pass
    return action


#: 契约 §1.11 的合盖动作枚举（`power.lid_action` / `power.lid_action_docked`）。
#: **四个值** —— 之前 backend 只列了前三个（nothing/suspend/hibernate），漏了
#: `shutdown`，而契约 `:233` 明确允许它。
LID_ACTIONS = ("nothing", "suspend", "hibernate", "shutdown")


SETTING_SPECS = {
    # ── 换栈后不再走 xfconf / gsettings / plank ────────────────────────────
    #
    # 这一批原本是 **Xfce 时代的桥**：`xfconf`（xfwm4 / xsettings /
    # xfce4-notifyd）、`gsettings`（GNOME）、`plank`（Plank dock）。
    # 换栈后这三个后端全部消失，于是读取会抛
    # `No such file or directory`（xfconf-query / gsettings）或
    # `读取值无效`（plank 配置文件不存在），写入同样失败。
    # ⇒ **用户打开设置，这些项全部读不出来。**
    #
    # 现在统一改成 `native`：读写 `~/.config/ming/settings.json` 的嵌套键
    # `<section>.<key>`（契约 §1.1 的完整键名约定），与所有新消费方
    # （`ming-shell` / `ming-powerd` / `ming-updated` / `ming-oobe`）一致。
    # 每条的 section / key / default / 范围都逐条核对了契约原文（行号见下）。
    "focus_mode": {
        "kind": "enum", "choices": ("click", "follows"),
        "backend": "native", "section": "desktop", "key": "window_focus",
        "default": "click",                     # 契约 :126
    },
    "window_raise_delay": {
        "kind": "int", "min": 0, "max": 2000,
        "backend": "native", "section": "desktop", "key": "raise_delay",
        "default": 0,                           # 契约 :129
    },
    # `cursor_size` / `text_scale` 已删除：**两头都死** ——
    # backend 指向上层已移除的 xfconf/gsettings，且 `ming-settings.py` 对它们
    # 零引用。同类能力分别由 `appearance.cursor_size`（契约 :103）与
    # `care.text_scale`（契约 :264，关怀模式页已在用）承担，不在这里重复。
    "notification_dnd": {
        "kind": "bool",
        "backend": "native", "section": "notifications", "key": "dnd",
        "default": False,                       # 契约 :207
    },
    "notification_history_size": {
        "kind": "int", "min": 10, "max": 200,
        "backend": "native", "section": "notifications", "key": "history_size",
        "default": 200,                         # 契约 :211（**不是旧 spec 的 20**）
    },
    "dock_icon_size": {
        "kind": "int", "min": 32, "max": 96,
        "backend": "native", "section": "dock", "key": "icon_size",
        "default": 48,                          # 契约 :149
    },
    "dock_zoom": {
        # 契约 `:154`：悬停放大的**总开关**（默认 true）。
        #
        # 为什么必须单独有这个键：`dock.zoom_max`（`:155`）只是"放大到多少"，
        # 而用户想"**彻底关掉**放大"时没有开关可关 —— 只能把 zoom_max 拖到
        # 110（仍会放大 10%）。这是"能调大小不能关功能"的缺陷。
        "kind": "bool",
        "backend": "native", "section": "dock", "key": "zoom",
        "default": True,                        # 契约 :154
    },
    "dock_zoom_percent": {
        # 范围从旧的 100–180 收到契约的 110–180（契约 :155）。
        "kind": "int", "min": 110, "max": 180,
        "backend": "native", "section": "dock", "key": "zoom_max",
        "default": 140,                         # 契约 :155
    },
    "dock_hide_mode": {
        "kind": "enum", "choices": ("never", "intellihide", "autohide"),
        "backend": "native", "section": "dock", "key": "hide_mode",
        "default": "intellihide",               # 契约 :150
    },
    "reduced_motion": {"kind": "bool", "backend": "local"},
    "compositor_profile": {
        "kind": "enum", "choices": ("auto", "software", "off"), "backend": "local",
    },
    # 合盖行为（契约 §1.11 `power.lid_action`）。
    #
    # **换栈后不再走 xfconf**：`xfconf-query` 随 Xfce 一起移除了，读它会失败；
    # 而唯一真正消费这个值的 `ming-powerd`（`desktop/powerd/ming_powerd.py`
    # 的 `apply_lid_conf`）读的是 **`settings.json` 的 `power.lid_action`**
    # （嵌套，见 `_power_section`）。两边本来永远对不上 —— 用户在设置里改合盖
    # 什么都发生不了。所以这里改成写同一份 settings.json 的嵌套键。
    "lid_close_action": {
        "kind": "enum", "choices": LID_ACTIONS,
        "backend": "native", "section": "power", "key": "lid_action",
        "default": "suspend",
    },
    # 契约 `:234` `power.lid_action_docked`（外接显示器时合盖）。
    # 之前**完全没有实现** —— powerd 读它、契约定义它，但没有任何写入口。
    "lid_close_action_docked": {
        "kind": "enum", "choices": LID_ACTIONS,
        "backend": "native", "section": "power", "key": "lid_action_docked",
        "default": "nothing",
    },
}


class SettingsBackend:
    def __init__(self, runner=default_runner, spawner=default_spawner, home=None,
                 system_autostart_dirs=None, application_dirs=None, waiter=time.sleep):
        self.runner = runner
        self.spawner = spawner
        self.waiter = waiter
        self.home = pathlib.Path(home or os.path.expanduser("~"))
        # 契约 §0.1 权威路径。旧路径若有遗留文件，构造时迁移一次（幂等）。
        self.local_path = self.home / SETTINGS_DIRNAME / SETTINGS_FILENAME
        migrate_legacy_settings(self.home)
        self.plank_path = self.home / ".config/plank/dock1/settings"
        self.autostart_dir = self.home / ".config/autostart"
        self.picom_autostart_path = self.autostart_dir / "picom.desktop"
        self.system_autostart_dirs = tuple(
            pathlib.Path(item) for item in (
                ("/etc/xdg/autostart",) if system_autostart_dirs is None
                else system_autostart_dirs))
        self.application_dirs = tuple(
            pathlib.Path(item) for item in (
                (self.home / ".local/share/applications", "/usr/local/share/applications",
                 "/usr/share/applications") if application_dirs is None
                else application_dirs))

    def _result(self, ok, key=None, value=None, error=""):
        return {"ok": bool(ok), "key": key, "value": value, "error": error}

    def _validate(self, spec, value):
        kind = spec["kind"]
        if kind == "bool":
            return parse_bool(value)
        if kind == "int":
            try:
                parsed = int(value)
            except (TypeError, ValueError):
                raise ValueError("需要整数")
            if not spec["min"] <= parsed <= spec["max"]:
                raise ValueError("有效范围是 %s-%s" % (spec["min"], spec["max"]))
            return parsed
        if kind == "float":
            try:
                parsed = float(value)
            except (TypeError, ValueError):
                raise ValueError("需要数字")
            if not spec["min"] <= parsed <= spec["max"]:
                raise ValueError("有效范围是 %s-%s" % (spec["min"], spec["max"]))
            return parsed
        if kind == "enum":
            if value not in spec["choices"]:
                raise ValueError("有效选项：%s" % "、".join(spec["choices"]))
            return value
        raise ValueError("未知设置类型")

    def _read_local(self):
        with _settings_lock(self.local_path, fcntl.LOCK_SH):
            return _read_settings_file(self.local_path)

    def _read_native(self, section, key):
        """读契约的嵌套键 `<section>.<key>`；缺失或 section 类型不对返回 None。

        **为什么嵌套**：契约 §1.1 规定"设置键的完整名 = `<section>.<key>`"，
        而所有新消费方（`ming-powerd` / `ming-updated` / `ming-oobe` /
        `ming-shell`）都按 `settings.get("<section>")` 读嵌套。`local` 后端
        写的是扁平键，那是 26.4.x 的旧约定 —— 两者不能混用。
        """
        data = self._read_local()
        sec = data.get(section)
        if not isinstance(sec, dict):
            return None
        return sec.get(key)

    def _write_native(self, section, key, value):
        """把 `<section>.<key>` 写进 settings.json（走 `_write_local` 的 flock + 原子替换）。

        **不动同一 section 里的其它键**：先把整个 section 读出来，只改这一个键
        再整体写回 —— 否则用户改合盖动作会把 `power.idle_*` 一起抹掉。
        """
        data = self._read_local()
        sec = data.get(section)
        if not isinstance(sec, dict):
            sec = {}
        sec[key] = value
        data[section] = sec
        self._write_local(data)

    def _write_local(self, data):
        # 先锁共享锁文件，再做原子替换：两个进程并发"读-改-写"时，
        # 后到者必须在对方替换完成后才能读旧值，杜绝 lost update。
        # （原子替换只保证"读到完整文件"，不保证"读到的不是被覆盖前的旧值"。）
        with _settings_lock(self.local_path, fcntl.LOCK_EX):
            self.local_path.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(
                prefix="settings-", dir=str(self.local_path.parent))
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(data, handle, ensure_ascii=False, indent=2, sort_keys=True)
                    handle.write("\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, self.local_path)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)

    def _plank_config(self):
        parser = configparser.ConfigParser(interpolation=None)
        parser.optionxform = str
        if self.plank_path.exists():
            parser.read(self.plank_path, encoding="utf-8")
        if not parser.has_section("PlankDockPreferences"):
            parser.add_section("PlankDockPreferences")
        return parser

    @staticmethod
    def _desktop_parser(path):
        parser = configparser.ConfigParser(interpolation=None, strict=False)
        parser.optionxform = str
        parser.read(path, encoding="utf-8")
        if not parser.has_section("Desktop Entry"):
            raise ValueError("启动项格式无效")
        return parser

    def _write_desktop_parser(self, path, parser):
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8") as handle:
            parser.write(handle, space_around_delimiters=False)

    @staticmethod
    def _snapshot_file(path):
        try:
            return True, path.read_bytes()
        except FileNotFoundError:
            return False, b""

    @staticmethod
    def _restore_file(path, snapshot):
        existed, content = snapshot
        if not existed:
            _unlink_if_exists(path)
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(prefix="restore-", dir=str(path.parent))
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(content)
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def _read_xfconf(self, channel, prop):
        rc, raw, error = self.runner(["xfconf-query", "-c", channel, "-p", prop])
        if rc != 0:
            raise RuntimeError(error or "无法读取 Xfconf")
        return raw

    def _write_xfconf(self, channel, prop, value, value_type):
        encoded = str(value).lower() if isinstance(value, bool) else str(value)
        rc, _out, error = self.runner([
            "xfconf-query", "-c", channel, "-p", prop,
            "-n", "-t", value_type, "-s", encoded])
        if rc != 0:
            raise RuntimeError(error or "写入 Xfconf 失败")

    def _picom_process(self):
        rc, output, _error = self.runner(["pgrep", "-a", "-x", "picom"])
        return rc == 0, output

    def _wait_for_picom(self, expected_running, attempts=30):
        running, output = self._picom_process()
        for _attempt in range(attempts - 1):
            if running == expected_running:
                break
            self.waiter(0.1)
            running, output = self._picom_process()
        return running, output

    def _running_picom_command(self, process_output, saved_profile):
        first_line = next((line.strip() for line in process_output.splitlines() if line.strip()), "")
        command_text = first_line.split(None, 1)[1] if " " in first_line else ""
        try:
            command = shlex.split(command_text)
        except ValueError:
            command = []
        if command and pathlib.Path(command[0]).name in {"picom", "ming-picom"}:
            return command
        return self._picom_command(saved_profile)

    @staticmethod
    def _picom_commands_match(expected, actual):
        if not expected or not actual:
            return expected == actual
        expected_exe = pathlib.Path(expected[0]).name
        actual_exe = pathlib.Path(actual[0]).name
        if expected_exe == "ming-picom":
            return actual_exe in {"ming-picom", "picom"}
        return expected_exe == actual_exe and tuple(expected[1:]) == tuple(actual[1:])

    def _picom_command(self, profile):
        if profile == "auto":
            return ["/usr/local/bin/ming-picom"]
        if profile == "software":
            return [
                "picom", "--config", "/etc/xdg/picom/picom-fallback.conf",
                "--log-level=warn"]
        return []

    def _write_picom_autostart(self, profile):
        try:
            parser = self._desktop_parser(self.picom_autostart_path)
        except (OSError, ValueError):
            parser = configparser.ConfigParser(interpolation=None)
            parser.optionxform = str
            parser.add_section("Desktop Entry")
            parser.set("Desktop Entry", "Type", "Application")
            parser.set("Desktop Entry", "Name", "Picom Compositor")
        command = self._picom_command(profile)
        parser.set("Desktop Entry", "Exec", " ".join(command) or "/usr/local/bin/ming-picom")
        enabled = profile != "off"
        parser.set("Desktop Entry", "Hidden", "false" if enabled else "true")
        parser.set("Desktop Entry", "X-GNOME-Autostart-enabled", "true" if enabled else "false")
        self._write_desktop_parser(self.picom_autostart_path, parser)

    def _capture_compositor_state(self):
        property_name = "/general/use_compositing"
        rc, xfwm_value, xfwm_error = self.runner([
            "xfconf-query", "-c", "xfwm4", "-p", property_name])
        if rc not in (0, 1):
            raise RuntimeError(xfwm_error or "无法读取 Xfwm 合成状态")
        running, process_output = self._picom_process()
        saved_profile = self._read_local().get("compositor_profile", "auto")
        return {
            "autostart": self._snapshot_file(self.picom_autostart_path),
            "local": self._snapshot_file(self.local_path),
            "xfwm_exists": rc == 0 and xfwm_value != "",
            "xfwm_value": xfwm_value,
            "picom_running": running,
            "picom_output": process_output,
            "picom_command": (
                self._running_picom_command(process_output, saved_profile) if running else []),
        }

    def _restore_compositor_state(self, snapshot):
        errors = []
        rc, _output, error = self.runner(["pkill", "-x", "picom"])
        if rc not in (0, 1):
            errors.append(error or "无法停止切换后的 Picom")
        residual_running, _residual_output = self._wait_for_picom(False)
        stopped_cleanly = not residual_running
        if residual_running:
            errors.append("切换后的 Picom 未能停止")
        try:
            self._restore_file(self.picom_autostart_path, snapshot["autostart"])
            self._restore_file(self.local_path, snapshot["local"])
        except OSError as exc:
            errors.append("无法恢复配置文件：%s" % exc)
        try:
            if snapshot["xfwm_exists"]:
                self._write_xfconf(
                    "xfwm4", "/general/use_compositing",
                    parse_bool(snapshot["xfwm_value"]), "bool")
            else:
                rc, _output, error = self.runner([
                    "xfconf-query", "-c", "xfwm4", "-p", "/general/use_compositing", "-r"])
                if rc not in (0, 1):
                    raise RuntimeError(error or "无法恢复 Xfwm 属性")
        except (RuntimeError, ValueError) as exc:
            errors.append(str(exc))
        if snapshot["picom_running"] and stopped_cleanly:
            try:
                self.spawner(snapshot["picom_command"])
            except OSError as exc:
                errors.append("无法重启原 Picom：%s" % exc)

        running, process_output = self._wait_for_picom(snapshot["picom_running"])
        if not stopped_cleanly:
            pass
        elif running != snapshot["picom_running"]:
            errors.append("原 Picom 运行状态未恢复")
        elif running:
            actual_command = self._running_picom_command(process_output, "auto")
            if not self._picom_commands_match(snapshot["picom_command"], actual_command):
                errors.append("原 Picom 命令参数未恢复")
        rc, xfwm_value, _error = self.runner([
            "xfconf-query", "-c", "xfwm4", "-p", "/general/use_compositing"])
        if snapshot["xfwm_exists"]:
            if rc != 0 or xfwm_value != snapshot["xfwm_value"]:
                errors.append("原 Xfwm 合成状态未恢复")
        elif rc == 0 and xfwm_value:
            errors.append("原 Xfwm 属性缺失状态未恢复")
        for path, key in (
            (self.picom_autostart_path, "autostart"), (self.local_path, "local")):
            try:
                current = self._snapshot_file(path)
            except OSError as exc:
                errors.append("无法验证配置文件：%s" % exc)
                continue
            if current != snapshot[key]:
                errors.append("%s 文件未恢复" % path.name)
        return errors

    def _apply_compositor_profile(self, profile):
        try:
            snapshot = self._capture_compositor_state()
        except (OSError, RuntimeError) as exc:
            return self._result(False, "compositor_profile", error=str(exc))
        try:
            self._write_picom_autostart(profile)
            self._write_xfconf("xfwm4", "/general/use_compositing", False, "bool")
            rc, _output, error = self.runner(["pkill", "-x", "picom"])
            if rc not in (0, 1):
                raise RuntimeError(error or "无法停止现有合成器")
            running, _output = self._wait_for_picom(False)
            if running:
                raise RuntimeError("现有 Picom 未能停止")
            if profile != "off":
                self.spawner(self._picom_command(profile))
                running, output = self._wait_for_picom(True)
                if not running:
                    raise RuntimeError("Picom 未能启动")
                if profile == "software" and "picom-fallback.conf" not in output:
                    raise RuntimeError("Picom 未使用软件兼容配置")
            data = self._read_local()
            data["compositor_profile"] = profile
            self._write_local(data)
            readback = self._compositor_readback()
            if not readback["ok"] or readback["value"] != profile:
                raise RuntimeError(readback.get("error") or "合成器设置写入后未生效")
            return readback
        except (OSError, RuntimeError) as exc:
            rollback_errors = self._restore_compositor_state(snapshot)
            message = str(exc)
            if rollback_errors:
                message += "；回滚异常：" + "；".join(rollback_errors)
            return self._result(False, "compositor_profile", error=message)

    def _compositor_readback(self):
        profile = self._read_local().get("compositor_profile", "auto")
        running, command = self._picom_process()
        if profile == "off":
            if running:
                return self._result(False, "compositor_profile", error="Picom 仍在运行")
            return self._result(True, "compositor_profile", "off")
        if not running:
            return self._result(False, "compositor_profile", error="Picom 未运行")
        if profile == "software" and "picom-fallback.conf" not in command:
            return self._result(False, "compositor_profile", error="软件兼容配置未生效")
        return self._result(True, "compositor_profile", profile)

    def get_value(self, key):
        spec = SETTING_SPECS.get(key)
        if not spec:
            return self._result(False, key, error="不支持的设置项")
        backend = spec["backend"]
        if backend == "local":
            if key == "compositor_profile":
                return self._compositor_readback()
            defaults = {"reduced_motion": False, "compositor_profile": "auto"}
            return self._result(True, key, self._read_local().get(key, defaults.get(key)))
        if backend == "plank":
            parser = self._plank_config()
            raw = parser.get("PlankDockPreferences", spec["key"], fallback="0")
        elif backend == "xfconf":
            rc, raw, error = self.runner([
                "xfconf-query", "-c", spec["channel"], "-p", spec["property"]])
            if rc != 0:
                return self._result(False, key, error=error or "无法读取 Xfconf")
        elif backend == "native":
            # 嵌套键：`settings.json` 的 `<section>.<key>`。
            #
            # **缺失 / 类型不对 / 超出范围一律回退契约默认，不报错** ——
            # 配置文件被手改坏不该让整页设置打不开（终端也起不来就没法自救）。
            # 这与契约 §0.1 处理未知枚举的思路一致：回退 + 记 warn，不崩。
            #
            # 用 `_validate` 做统一的类型与范围校验（bool/int/float/enum 四种
            # kind 都覆盖），而不是像早先只有 enum 时那样直接比 `choices` ——
            # 后者对 int/bool 会 `KeyError`。
            raw = self._read_native(spec["section"], spec["key"])
            if raw is None:
                return self._result(True, key, spec["default"])
            try:
                return self._result(True, key, self._validate(spec, raw))
            except (TypeError, ValueError):
                return self._result(True, key, spec["default"])
        elif backend == "gsettings":
            rc, raw, error = self.runner([
                "gsettings", "get", spec["schema"], spec["property"]])
            if rc != 0:
                return self._result(False, key, error=error or "无法读取 GSettings")
        else:
            return self._result(False, key, error="未知设置后端")
        try:
            value = spec.get("decode", lambda item: self._validate(spec, item))(raw)
        except (TypeError, ValueError) as exc:
            return self._result(False, key, error="读取值无效：%s" % exc)
        return self._result(True, key, value)

    def set_value(self, key, value):
        spec = SETTING_SPECS.get(key)
        if not spec:
            return self._result(False, key, error="不支持的设置项")
        try:
            validated = self._validate(spec, value)
        except ValueError as exc:
            return self._result(False, key, error=str(exc))
        encoded = spec.get("encode", lambda item: item)(validated)
        backend = spec["backend"]
        if backend == "local":
            if key == "compositor_profile":
                return self._apply_compositor_profile(validated)
            data = self._read_local()
            data[key] = validated
            self._write_local(data)
        elif backend == "plank":
            parser = self._plank_config()
            parser.set("PlankDockPreferences", spec["key"], str(encoded))
            self.plank_path.parent.mkdir(parents=True, exist_ok=True)
            with self.plank_path.open("w", encoding="utf-8") as handle:
                parser.write(handle, space_around_delimiters=False)
        elif backend == "xfconf":
            value_type = spec.get(
                "xfconf_type",
                {"bool": "bool", "int": "int", "float": "double"}.get(spec["kind"], "string"))
            rc, _out, error = self.runner([
                "xfconf-query", "-c", spec["channel"], "-p", spec["property"],
                "-n", "-t", value_type, "-s", str(encoded).lower() if isinstance(encoded, bool) else str(encoded)])
            if rc != 0:
                return self._result(False, key, error=error or "写入 Xfconf 失败")
        elif backend == "native":
            self._write_native(spec["section"], spec["key"], validated)
        elif backend == "gsettings":
            rc, _out, error = self.runner([
                "gsettings", "set", spec["schema"], spec["property"], str(encoded)])
            if rc != 0:
                return self._result(False, key, error=error or "写入 GSettings 失败")
        readback = self.get_value(key)
        if not readback["ok"]:
            return readback
        if readback["value"] != validated:
            return self._result(False, key, readback["value"], "设置写入后未生效")
        return readback

    def list_audio_devices(self, kind):
        if kind not in ("input", "output"):
            return self._result(False, kind, error="音频设备类型无效")
        collection = "sources" if kind == "input" else "sinks"
        rc, output, error = self.runner(["pactl", "list", "short", collection])
        if rc != 0:
            return self._result(False, kind, error=error or "无法读取音频设备")
        current = self.get_audio_device(kind)
        if not current["ok"]:
            return current
        items = []
        for line in output.splitlines():
            fields = line.split("\t")
            if len(fields) < 2:
                continue
            name = fields[1].strip()
            if not name or (kind == "input" and name.endswith(".monitor")):
                continue
            items.append({
                "id": name,
                "label": self._audio_device_label(kind, name),
                "selected": name == current["value"],
            })
        return {"ok": True, "kind": kind, "value": current["value"], "items": items, "error": ""}

    @staticmethod
    def _audio_device_label(kind, name):
        """Turn PulseAudio implementation names into safe, actionable labels."""
        lowered = name.lower()
        if kind == "output":
            if "hdmi" in lowered or "displayport" in lowered or "dp-" in lowered:
                return "HDMI / 显卡音频"
            if lowered.startswith("bluez_output"):
                return "蓝牙音频"
            if ".usb" in lowered or "usb_" in lowered:
                return "USB 音频设备"
            if "analog" in lowered and ("alsa_output.pci" in lowered or "platform" in lowered):
                return "主板模拟输出（内置扬声器，例如 ALC887）"
            return "其他音频输出"
        if lowered.startswith("bluez_input"):
            return "蓝牙麦克风"
        if ".usb" in lowered or "usb_" in lowered:
            return "USB 麦克风"
        if "analog" in lowered and ("alsa_input.pci" in lowered or "platform" in lowered):
            return "主板模拟输入（内置麦克风）"
        return "其他音频输入"

    def get_audio_device(self, kind):
        command = {
            "input": ["pactl", "get-default-source"],
            "output": ["pactl", "get-default-sink"],
        }.get(kind)
        if not command:
            return self._result(False, kind, error="音频设备类型无效")
        rc, output, error = self.runner(command)
        return self._result(rc == 0, kind, output if rc == 0 else None,
                            error if rc != 0 else "")

    def set_audio_device(self, kind, name):
        listed = self.list_audio_devices(kind)
        if not listed["ok"]:
            return listed
        allowed = {item["id"] for item in listed["items"]}
        if name not in allowed:
            return self._result(False, kind, error="音频设备不存在")
        command = ["pactl", "set-default-source" if kind == "input" else "set-default-sink", name]
        rc, _output, error = self.runner(command)
        if rc != 0:
            return self._result(False, kind, error=error or "无法切换音频设备")
        readback = self.get_audio_device(kind)
        if not readback["ok"] or readback["value"] != name:
            return self._result(False, kind, readback.get("value"), "音频设备写入后未生效")
        if kind == "output":
            try:
                data = self._read_local()
                data["audio_output_selection"] = name
                self._write_local(data)
            except OSError as exc:
                return self._result(False, kind, name, "已切换输出但无法保存选择：%s" % exc)
        return readback

    @staticmethod
    def _valid_audio_output_id(name):
        """Persist only a PulseAudio sink identifier already validated by the UI."""
        return bool(
            isinstance(name, str) and 1 <= len(name) <= 512 and
            re.fullmatch(r"[A-Za-z0-9_.:+@=-]+", name))

    def remember_audio_output(self, name):
        """Persist an explicit output choice after DeviceControl has read it back."""
        if not self._valid_audio_output_id(name):
            return self._result(False, "audio_output_selection",
                                error="音频输出标识无效，未保存选择。")
        try:
            data = self._read_local()
            data["audio_output_selection"] = name
            self._write_local(data)
        except OSError as exc:
            return self._result(False, "audio_output_selection", name,
                                "无法保存音频输出选择：%s" % exc)
        return self._result(True, "audio_output_selection", name)

    def _application_entries(self):
        entries = {}
        seen = set()
        for directory in self.application_dirs:
            try:
                paths = sorted(directory.glob("*.desktop"))
            except OSError:
                continue
            for path in paths:
                if path.name in seen:
                    continue
                seen.add(path.name)
                try:
                    parser = self._desktop_parser(path)
                except (OSError, ValueError):
                    continue
                section = parser["Desktop Entry"]
                if (parse_bool(section.get("Hidden", "false")) or
                        parse_bool(section.get("NoDisplay", "false"))):
                    continue
                entries[path.name] = parser
        return entries

    @staticmethod
    def _app_matches_role(parser, role):
        section = parser["Desktop Entry"]
        categories = set(filter(None, section.get("Categories", "").split(";")))
        mime_types = set(filter(None, section.get("MimeType", "").split(";")))
        return {
            "browser": "WebBrowser" in categories or "x-scheme-handler/http" in mime_types,
            "mail": "Email" in categories or "x-scheme-handler/mailto" in mime_types,
            "files": "FileManager" in categories or "inode/directory" in mime_types,
        }.get(role, False)

    def get_default_app(self, role):
        if role == "browser":
            command = ["xdg-settings", "get", "default-web-browser"]
        elif role in ("mail", "files"):
            mime = "x-scheme-handler/mailto" if role == "mail" else "inode/directory"
            command = ["xdg-mime", "query", "default", mime]
        else:
            return self._result(False, role, error="默认应用类型无效")
        rc, output, error = self.runner(command)
        return self._result(rc == 0, role, output if rc == 0 else None,
                            error if rc != 0 else "")

    def list_default_apps(self, role):
        current = self.get_default_app(role)
        if not current["ok"]:
            return current
        items = []
        for name, parser in self._application_entries().items():
            if not self._app_matches_role(parser, role):
                continue
            section = parser["Desktop Entry"]
            label = section.get("Name[zh_CN]", section.get("Name", name))
            items.append({"id": name, "label": label, "selected": name == current["value"]})
        items.sort(key=lambda item: item["label"].casefold())
        return {"ok": True, "kind": role, "value": current["value"], "items": items, "error": ""}

    def set_default_app(self, role, desktop_name):
        desktop_name = pathlib.Path(desktop_name).name
        listed = self.list_default_apps(role)
        if not listed["ok"]:
            return listed
        if desktop_name not in {item["id"] for item in listed["items"]}:
            return self._result(False, role, error="应用未安装或不支持该用途")
        if role == "browser":
            command = ["xdg-settings", "set", "default-web-browser", desktop_name]
        else:
            mime = "x-scheme-handler/mailto" if role == "mail" else "inode/directory"
            command = ["xdg-mime", "default", desktop_name, mime]
        rc, _output, error = self.runner(command)
        if rc != 0:
            return self._result(False, role, error=error or "无法设置默认应用")
        readback = self.get_default_app(role)
        if not readback["ok"] or readback["value"] != desktop_name:
            return self._result(False, role, readback.get("value"), "默认应用写入后未生效")
        return readback

    def _autostart_paths(self):
        result = {}
        directories = (self.autostart_dir,) + self.system_autostart_dirs
        for directory in directories:
            try:
                paths = sorted(directory.glob("*.desktop"))
            except OSError:
                continue
            for path in paths:
                result.setdefault(path.name, path)
        return result

    def list_autostart(self):
        items = []
        for name, path in sorted(self._autostart_paths().items()):
            try:
                parser = self._desktop_parser(path)
            except (OSError, ValueError):
                continue
            section = parser["Desktop Entry"]
            hidden = parse_bool(section.get("Hidden", "false"))
            enabled = parse_bool(section.get("X-GNOME-Autostart-enabled", "true")) and not hidden
            items.append({
                "id": name,
                "label": section.get("Name[zh_CN]", section.get("Name", name)),
                "enabled": enabled,
                "protected": name in PROTECTED_AUTOSTART,
            })
        return {"ok": True, "items": items, "error": ""}

    def set_autostart(self, name, enabled):
        name = pathlib.Path(name).name
        if name in PROTECTED_AUTOSTART and not parse_bool(enabled):
            return self._result(False, name, error="该项目是 Ming 系统必需服务，不能禁用")
        source = self._autostart_paths().get(name)
        if source is None:
            return self._result(False, name, error="未找到启动项")
        try:
            parser = self._desktop_parser(source)
        except (OSError, ValueError):
            return self._result(False, name, error="启动项格式无效")
        enabled = parse_bool(enabled)
        parser.set("Desktop Entry", "Hidden", "false" if enabled else "true")
        parser.set("Desktop Entry", "X-GNOME-Autostart-enabled", "true" if enabled else "false")
        self._write_desktop_parser(self.autostart_dir / name, parser)
        current = next(
            (item for item in self.list_autostart()["items"] if item["id"] == name), None)
        if current is None or current["enabled"] != enabled:
            return self._result(False, name, error="启动项写入后未生效")
        return self._result(True, name, enabled)

    def list_settings(self):
        return {key: self.get_value(key) for key in sorted(SETTING_SPECS)}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    backend = SettingsBackend()
    if not argv or argv[0] == "list":
        result = {"ok": True, "settings": backend.list_settings()}
    elif argv[0] == "get" and len(argv) == 2:
        result = backend.get_value(argv[1])
    elif argv[0] == "set" and len(argv) == 3:
        try:
            value = json.loads(argv[2])
        except ValueError:
            value = argv[2]
        result = backend.set_value(argv[1], value)
    elif argv[0] == "audio" and len(argv) == 3 and argv[1] == "list":
        result = backend.list_audio_devices(argv[2])
    elif argv[0] == "audio" and len(argv) == 3 and argv[1] == "get":
        result = backend.get_audio_device(argv[2])
    elif argv[0] == "audio" and len(argv) == 4 and argv[1] == "set":
        result = backend.set_audio_device(argv[2], argv[3])
    elif (argv[0] == "audio" and len(argv) == 4 and argv[1] == "remember" and
          argv[2] == "output"):
        result = backend.remember_audio_output(argv[3])
    elif argv[0] == "default-app" and len(argv) == 3 and argv[1] == "list":
        result = backend.list_default_apps(argv[2])
    elif argv[0] == "default-app" and len(argv) == 3 and argv[1] == "get":
        result = backend.get_default_app(argv[2])
    elif argv[0] == "default-app" and len(argv) == 4 and argv[1] == "set":
        result = backend.set_default_app(argv[2], argv[3])
    elif argv[0] == "autostart" and len(argv) == 2 and argv[1] == "list":
        result = backend.list_autostart()
    elif argv[0] == "autostart" and len(argv) == 3:
        result = backend.set_autostart(argv[1], parse_bool(argv[2]))
    else:
        result = {"ok": False, "error": "用法：ming-settings-backend [list|get|set|audio|default-app|autostart]"}
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
