# 职责：ming-terminal（GTK4 + VTE 终端）的构建定义。
# 契约：docs/design/ming-desktop-ipc-summary.md（§7 命名与端口约定）
#       docs/build/desktop-build.md（§3.1 路径映射）
# 状态：M4 第 1 步（最小可用 + 关闭键三条路径；多标签/缩放未做）
# 负责人：ming-terminal（标准工具）
#
# --- 语言 ---
# Python + PyGObject（GTK4 + Vte-2.91）。与 shell 同一套理由：
# 现有 assets/ming-*.py 全是 Python，迁移成本最低；改 C 也不动目录结构。
#
# --- 安装布局（docs/build/desktop-build.md §3.1）---
#   <prefix>/bin/ming-term                 ← 入口脚本（无编译）
#   <prefix>/lib/ming-os/ming_terminal.py  ← 逻辑（与 shell 同目录，平铺单文件）
# 入口脚本按 <prefix>/bin/ming-term → <prefix>/lib/ming-os 的相对偏移找逻辑
# （见 desktop/terminal/ming-term 的 _installed_pkg_dir()），两者必须同 prefix。

py3_term = import('python').find_installation('python3', required: true)

# 与 desktop/shell/meson.build 共用同一个 lib 目录：<prefix>/lib/ming-os。
# 同目录平铺的好处是入口脚本的偏移查找规则只有一条。
ming_terminal_libdir = get_option('prefix') / get_option('libdir') / 'ming-os'

# 入口脚本：装到 bindir（默认 /usr/local/bin），必须可执行。
install_data(
  'ming-term',
  install_dir: get_option('bindir'),
  install_mode: 'rwxr-xr-x',
)

# 逻辑：单文件（不是包），所以用 install_data 而不是 install_subdir。
install_data(
  'ming_terminal.py',
  install_dir: ming_terminal_libdir,
  install_mode: 'rw-r--r--',
)

# 依赖可见性检查：**构建期**给出可读提示，而不是等到用户点图标时静默失败。
# 不阻塞构建（构建机可能只编 C 组件）。
# 注意 Vte 的 GI 命名空间在 Debian 是 vte-2.91-gtk4（trixie 提供 3.91）。
python_vte = run_command(
  py3_term,
  ['-c', 'import gi; gi.require_version("Gtk", "4.0"); ' +
         'gi.require_version("Vte", "3.91"); ' +
         'from gi.repository import Gtk, Vte'],
  check: false,
)
if python_vte.returncode() != 0
  warning('PyGObject + gir1.2-gtk-4.0 + gir1.2-vte-3.91 未就绪：'
          + 'ming-term 装上后无法运行。'
          + ' 请安装 python3-gi / gir1.2-gtk-4.0 / gir1.2-vte-3.91。'
          + ' （本检查不阻塞构建，只提示。）')
endif

# 同一份 lib 目录被 shell 与 terminal 共用：装到同一个 prefix 下不会互相覆盖。
summary({
  'ming-terminal': 'M4-1: GTK4+VTE terminal, 3 close paths (button / Ctrl+Shift+W / child-exited)',
  'entry': get_option('bindir') / 'ming-term',
  'python module': ming_terminal_libdir / 'ming_terminal.py',
  'pygobject gtk4+vte': python_vte.returncode() == 0 ? 'ok' : 'MISSING (see warning above)',
}, section: 'ming-terminal')
