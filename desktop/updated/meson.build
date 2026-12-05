# 职责：ming-updated（更新守护）的构建定义。
# 契约：docs/design/ming-desktop-config-schema.md §1.14（update.*）
#       docs/build/desktop-build.md §3.1（路径映射）
# 状态：M6 前置（session 的 COMP_UPDATED 点名要它，但它此前从未存在）
# 负责人：ming-updated（更新守护）
#
# --- 语言 ---
# Python。与 oobe / shell / terminal 同一套理由。
# **与它们的关键差别：本组件不依赖 GTK/PyGObject。**
# 它是守护进程，跟着会话跑但不画界面（通知走 shell 的 notify）。
# 所以这里**没有** PyGObject 检查 —— 少了 GTK 依赖恰恰是它能在最小环境跑的原因。
#
# --- 安装布局（docs/build/desktop-build.md §3.1）---
#   <prefix>/bin/ming-updated                ← 入口脚本（无编译）
#   <prefix>/lib/ming-os/ming_updated.py     ← 守护逻辑（定时器 + 调 ming-update）
#   <prefix>/lib/ming-os/updated_model.py    ← 纯逻辑（零 I/O，可单测）
# 入口脚本按 <prefix>/bin/ming-updated → <prefix>/lib/ming-os 的相对偏移找逻辑
# （见 desktop/updated/ming-updated 的 _installed_pkg_dir()），两者必须同 prefix。
#
# --- 为什么 logic 与 model 分开 ---
# updated_model.py 里的判定（尤其 should_reboot）是**能自主伤害用户**的那一类：
# 自动重启会丢掉正在编辑的文档。这类判定必须能被穷举单测 ——
# 混进定时器回调里就只能靠"跑起来看看"来验，而那种验证是碰运气的。

# 与 shell / oobe / terminal 共用同一个 lib 目录：<prefix>/lib/ming-os。
ming_updated_libdir = get_option('prefix') / get_option('libdir') / 'ming-os'

# 入口脚本：装到 bindir（默认 /usr/local/bin），必须可执行。
install_data(
  'ming-updated',
  install_dir: get_option('bindir'),
  install_mode: 'rwxr-xr-x',
)

install_data(
  'ming_updated.py',
  install_dir: ming_updated_libdir,
  install_mode: 'rw-r--r--',
)
install_data(
  'updated_model.py',
  install_dir: ming_updated_libdir,
  install_mode: 'rw-r--r--',
)

# 运行期依赖可见性：`ming-update` 是 26.4.x 继承下来的 OTA CLI
# （由 modules/06_ota_update.sh 的 deploy_ota_cli() 部署到 /usr/local/bin）。
# **缺它不是构建错误** —— 开发机上没有它是正常的，守护进程会记一行然后跳过检查。
ming_update_cli = find_program('ming-update', required: false)
if not ming_update_cli.found()
  warning('`ming-update` CLI 未找到：ming-updated 装上后能跑，但不会真正检查更新。'
          + ' （它由 modules/06_ota_update.sh 的 deploy_ota_cli() 部署；'
          + ' 本检查不阻塞构建。）')
endif

# 纯逻辑单测不依赖任何东西 —— 显式登记，让 `meson test` 也能跑到。
# 用 discover 而不是逐个列出：新增用例不必改 meson。
py3_updated = import('python').find_installation('python3', required: true)
test(
  'updated-model',
  py3_updated,
  args: ['-m', 'unittest', 'discover', '-s', 'tests', '-p', 'test_*.py'],
  workdir: meson.current_source_dir(),
  env: ['PYTHONPATH=' + meson.current_source_dir()],
  timeout: 60,
)

summary({
  'ming-updated': 'M6-pre: schedule + gate + never auto-reboot without confirmation',
  'entry': get_option('bindir') / 'ming-updated',
  'python modules': ming_updated_libdir / 'ming_updated.py' + ', updated_model.py',
  'gtk dependency': 'none (headless daemon by design)',
  'ming-update cli': ming_update_cli.found() ? 'found' : 'MISSING (see warning above)',
}, section: 'ming-updated')
