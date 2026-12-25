# 职责：ming-oobe（首次启动引导）的构建定义。
# 契约：docs/design/ming-desktop-config-schema.md §1.15（§1.4 主题、§1.13 关怀、§0.1 枚举回退）
#       docs/build/desktop-build.md §3.1（路径映射）
# 状态：M5 第 1 步（步骤机 + 可中断续做 + 禁止关闭；未接 ming-shell 自动拉起）
# 负责人：ming-oobe（首次启动引导）
#
# --- 语言 ---
# Python + PyGObject（GTK4）。与 shell / terminal 同一套理由：
# 现有 assets/ming-*.py 全是 Python；改 C 也不动目录结构。
#
# --- 安装布局（docs/build/desktop-build.md §3.1）---
#   <prefix>/bin/ming-oobe              ← 入口脚本（无编译）
#   <prefix>/lib/ming-os/ming_oobe.py   ← 界面（与 shell / terminal 同目录，平铺）
#   <prefix>/lib/ming-os/oobe_model.py  ← 纯逻辑（零 GTK，可单测）
# 入口脚本按 <prefix>/bin/ming-oobe → <prefix>/lib/ming-os 的相对偏移找逻辑
# （见 desktop/oobe/ming-oobe 的 _installed_pkg_dir()），两者必须同 prefix。
#
# --- 为什么 oobe_model.py 与 ming_oobe.py 分两个文件装 ---
# oobe_model.py 是纯逻辑（零 GTK），单测直接 import 它，不需要 GTK 环境。
# 把它与 GTK 界面混在一个文件里会让 `tests/test_oobe_model.py` 变成"必须装 GTK 才能跑"，
# 而 OOBE 的续做逻辑恰恰是**最该在任何机器上都能验**的部分
# （它决定"用户中断后从哪一步继续"，错了会让小白每次都从头再来）。

py3_oobe = import('python').find_installation('python3', required: true)

# 与 shell / terminal 共用同一个 lib 目录：<prefix>/lib/ming-os。
ming_oobe_libdir = get_option('prefix') / get_option('libdir') / 'ming-os'

# 入口脚本：装到 bindir（默认 /usr/local/bin），必须可执行。
install_data(
  'ming-oobe',
  install_dir: get_option('bindir'),
  install_mode: 'rwxr-xr-x',
)

# 界面 + 纯逻辑：单文件（不是包），所以用 install_data 而不是 install_subdir。
install_data(
  'ming_oobe.py',
  install_dir: ming_oobe_libdir,
  install_mode: 'rw-r--r--',
)
install_data(
  'oobe_model.py',
  install_dir: ming_oobe_libdir,
  install_mode: 'rw-r--r--',
)

install_subdir('oobe-art27', install_dir: ming_oobe_libdir)

# 依赖可见性检查：**构建期**给出可读提示，而不是等用户第一次开机时黑屏。
# 不阻塞构建（构建机可能只编 C 组件）。
python_gtk4 = run_command(
  py3_oobe,
  ['-c', 'import gi; gi.require_version("Gtk", "4.0"); ' +
         'gi.require_version("Gdk", "4.0"); ' +
         'from gi.repository import Gtk, Gdk'],
  check: false,
)
if python_gtk4.returncode() != 0
  warning('PyGObject + gir1.2-gtk-4.0 未就绪：'
          + 'ming-oobe 装上后无法显示界面。'
          + ' 请安装 python3-gi / gir1.2-gtk-4.0。'
          + ' （本检查不阻塞构建，只提示。）')
endif

# 纯逻辑单测不依赖 GTK —— 显式登记，让 `meson test` 也能跑到。
# 用 discover 而不是逐个列出：新增用例不必改 meson。
test(
  'oobe-model',
  py3_oobe,
  args: ['-m', 'unittest', 'discover', '-s', 'tests', '-p', 'test_*.py'],
  workdir: meson.current_source_dir(),
  env: ['PYTHONPATH=' + meson.current_source_dir()],
  timeout: 60,
)

summary({
  'ming-oobe': 'Ming 27: offline welcome + resumable + skip',
  'entry': get_option('bindir') / 'ming-oobe',
  'python modules': ming_oobe_libdir / 'ming_oobe.py' + ', oobe_model.py',
  'pygobject gtk4': python_gtk4.returncode() == 0 ? 'ok' : 'MISSING (see warning above)',
}, section: 'ming-oobe')
