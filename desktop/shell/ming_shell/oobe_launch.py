"""Read shell settings and start onboarding only after an installer attestation."""

import json
import os
import shutil
import subprocess


def settings_path():
    """用户设置的契约权威路径：`~/.config/ming/settings.json`（config-schema.md:20）。

    与 ming-settings / ming-tokens / ming-wm 用的是**同一个文件** ——
    B19 修过一次"双路径分叉"（GUI 写 `ming-os/`、WM 读 `ming/`），
    用户改了设置却不生效。**不要**在这里另开一条路径。
    """
    base = os.environ.get("XDG_CONFIG_HOME")
    if not base:
        base = os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "ming", "settings.json")


def read_settings(path=None):
    """读 settings.json；任何失败都返回 `{}`（调用方按"键缺失"处理）。

    **不可抛**：OOBE 判定必须在"配置文件恰好坏掉"的机器上仍然能得出
    保守结论。配置缺失无法证明这是一次全新安装。抛异常会让 shell
    在 do_startup 里崩掉，那比没有引导更糟。
    """
    target = path or settings_path()
    try:
        with open(target, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def fresh_install_pending(runner=None):
    """An update never inherits the installer-only root receipt."""
    try:
        result = (runner or subprocess.run)(
            ["/usr/libexec/ming-first-run", "pending"], timeout=2,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            check=False,
        )
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def locate_oobe(package_dir=None):
    """返回 `ming-oobe` 可执行文件路径；找不到返回 None。

    两条路：
      ① `PATH` —— 装好的系统（`install_data` 到 `<prefix>/bin`）
      ② 与本包同级的 `desktop/oobe/ming-oobe` —— 开发树
    开发树布局：本文件在 `desktop/shell/ming_shell/oobe_launch.py`，
    OOBE 在 `desktop/oobe/ming-oobe`，所以往上三级到 `desktop/` 再进 `oobe/`。
    """
    found = shutil.which("ming-oobe")
    if found:
        return found
    here = package_dir or os.path.dirname(os.path.realpath(__file__))
    desktop = os.path.dirname(os.path.dirname(here))     # .../desktop
    candidate = os.path.join(desktop, "oobe", "ming-oobe")
    return candidate if os.path.isfile(candidate) else None


def launch_oobe(spawn=None, path=None):
    """拉起 OOBE，**不阻塞**。返回 (ok, detail)。

    OOBE 是**独立进程**：shell 不等它、不看它的输出、它崩了也不影响 shell。
    契约 §1.15 要的是"必须自动拉起"，不是"必须由 shell 托管它的生命周期"。

    `spawn` 可注入（测试用），默认 `subprocess.Popen` —— Popen 立即返回，
    不会卡住 Gtk.Application 的 do_startup。
    """
    exe = path if path is not None else locate_oobe()
    if not exe:
        return False, "ming-oobe not found (PATH and desktop/oobe/)"
    spawn = spawn or subprocess.Popen
    try:
        spawn([exe])
    except (OSError, ValueError) as exc:
        return False, "spawn failed: %s" % exc
    return True, exe
