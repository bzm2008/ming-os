# 职责：OOBE 的**拉起侧**全部 I/O（读 settings.json、定位 ming-oobe、spawn），
#       零 gi / 零 GTK —— 因此可在 macOS / CI 上单测。
# 契约：docs/design/ming-desktop-config-schema.md §1.15
#         "`oobe.completed = false` 时，`ming-shell` 必须自动拉起 OOBE，
#          且**禁止**用户关闭它（只能最小化）。"
# 状态：M5 第 1 步 —— OOBE 本体已在 `desktop/oobe/`（1019 行），本模块只管"该不该拉、怎么拉"。
# 负责人：ming-shell（桌面外壳）
#
# --- 为什么把这三个函数从 app_gtk.py 挪出来 ---
# app_gtk.py 一开头就 `import gi`，在 macOS / CI 上根本 import 不了 ——
# 判定"该不该拉 OOBE"是**纯 I/O + 纯逻辑**，不该被 GTK 绑死。
# 挪出来之后 launch_oobe() 可以用假 spawn 单测，而真正无法单测的
# 只剩 _attach_oobe() 那一行调用，这是最小的不可测面。
#
# --- 为什么"判定"在 shell_model.py，而"动作"在这里 ---
# `should_launch_oobe(settings)` 是纯函数（给定 dict 返回 bool），放在
# shell_model.py 与其它 §1.x 判定同处；本模块只做"读文件 / 找可执行 / spawn"。
# 这样"从严判定"这条规则有独立单测，不会因为 I/O 失败路径被绕过。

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
    **保守**结论（缺失 → 当作未完成 → 拉起引导）。抛异常会让 shell
    在 do_startup 里崩掉，那比没有引导更糟。
    """
    target = path or settings_path()
    try:
        with open(target, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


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
