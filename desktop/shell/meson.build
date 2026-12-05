# 职责：ming-shell（GTK4）的构建定义。单实例单进程，一个进程里同时画顶栏、
#       （后续）dock、桌面图标、OSD、通知；提供 os.ming.Shell1、
#       org.freedesktop.Notifications、org.freedesktop.ScreenSaver。
# 契约：docs/design/ming-desktop-dbus-api.md（§1 Shell1、§6 Notifications、§7 锁屏）
#       docs/design/ming-desktop-config-schema.md（§2 shell.json、§5 令牌）
#       docs/build/desktop-build.md（§3.1 路径映射）
# 状态：M3 第 1 步（顶栏骨架 + 真实就绪 IPC；dock/桌面/OSD/通知在第 2–5 步）
# 负责人：ming-shell（桌面外壳）
#
# --- 语言选择 ---
# 契约没钉死语言。当前按 Python + PyGObject 组织（ming_shell/*.py）：GTK4 的
# Python 绑定由 gir1.2-gtk-4.0 提供，且现有 assets/ming-*.py 全是 Python，
# 迁移成本最低。若后续改 C11 + GTK4，本文件改成 C 目标即可，目录结构不变。
#
# --- 安装布局（docs/build/desktop-build.md §3.1 冻结的路径）---
#   <prefix>/bin/ming-shell                ← 入口脚本（Python，无编译）
#   <prefix>/lib/ming-os/ming_shell/*.py   ← 包
# 入口脚本按 <prefix>/bin/ming-shell → <prefix>/lib/ming-os 的相对偏移找包
# （见 desktop/shell/ming-shell 的 _installed_pkg_dir()），两者必须同 prefix。

py3 = import('python').find_installation('python3', required: true)

# 包安装目录：<prefix>/lib/ming-os（与 tests/desktop/harness.py 的
# COMPONENT_SEARCH_PATHS、modules/03_desktop.sh 的 lib_dir 一致）。
ming_shell_libdir = get_option('prefix') / get_option('libdir') / 'ming-os'

# 入口脚本：装到 bindir（默认 prefix/bin = /usr/local/bin）。
# install_mode 必须可执行 —— ming-session 直接 execlp("ming-shell")。
install_data(
  'ming-shell',
  install_dir: get_option('bindir'),
  install_mode: 'rwxr-xr-x',
)

# Python 包：只装 .py（exclude __pycache__）。
install_subdir(
  'ming_shell',
  install_dir: ming_shell_libdir,
  strip_directory: false,
  exclude_directories: ['__pycache__'],
)

# 依赖可见性检查：缺失时**构建期**给出可读提示，而不是等到登录时黑屏。
# 不阻塞构建（构建机可能只编 C 组件）。
python_gi = run_command(
  py3,
  ['-c', 'import gi; gi.require_version("Gtk", "4.0"); from gi.repository import Gtk'],
  check: false,
)
if python_gi.returncode() != 0
  warning('PyGObject + gir1.2-gtk-4.0 未就绪：ming-shell 装上后无法运行。'
          + ' 请安装 python3-gi / gir1.2-gtk-4.0。'
          + ' （本检查不阻塞构建，只提示。）')
endif

summary({
  'ming-shell': 'M3-1: single-instance GTK4 shell + topbar + 1Hz clock + readiness IPC ping',
  'entry': get_option('bindir') / 'ming-shell',
  'python package': ming_shell_libdir / 'ming_shell',
  'pygobject gtk4': python_gi.returncode() == 0 ? 'ok' : 'MISSING (see warning above)',
}, section: 'ming-shell')
