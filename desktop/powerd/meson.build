# 职责：ming-powerd（电源守护）的构建定义。
# 契约：docs/design/ming-desktop-config-schema.md §1.11（power.*）
#       docs/build/desktop-build.md §3.1（路径映射）
# 状态：M6 前置（session 的 COMP_POWER 点名要它，但它此前从未存在）
# 负责人：ming-powerd（电源守护）
#
# --- 语言 ---
# Python。与 oobe / shell / terminal / updated 同一套理由。
# **与 shell/oobe/terminal 的关键差别：本组件不依赖 GTK/PyGObject。**
# 它是守护进程，跟着会话跑但不画界面（通知走 notify-send）。
# 所以这里**没有** PyGObject 检查 —— 少了 GTK 依赖恰恰是它能在最小环境跑的原因。
#
# --- 安装布局（docs/build/desktop-build.md §3.1）---
#   <prefix>/bin/ming-powerd                 ← 入口脚本（无编译）
#   <prefix>/lib/ming-os/ming_powerd.py      ← 守护逻辑（轮询 + 动作）
#   <prefix>/lib/ming-os/powerd_model.py     ← 纯逻辑（零 I/O，可单测）
# 入口脚本按 <prefix>/bin/ming-powerd → <prefix>/lib/ming-os 的相对偏移找逻辑
# （见 desktop/powerd/ming-powerd 的 _installed_pkg_dir()），两者必须同 prefix。
#
# --- 为什么 logic 与 model 分开 ---
# powerd_model.py 里的判定是**"错了会让用户丢工作"**的那一类：
#   · 电量告警漏报 → 笔记本电量耗尽直接断电
#   · 自动挂起误报 → 用户正在写文档时被挂起
#   · critical >= low 不回退 → 强制挂起阈值永远追不上警告阈值
# 这类判定必须能被穷举单测（含"充电中绝不报警"这种反直觉但必需的分支）。
# 混进轮询回调里就只能靠"跑起来看看"来验，而那种验证是碰运气的。
#
# --- 与 26.4.x 已有电源链路的关系（不重复实现）---
#   · 电源键：assets/ming-power-key.sh（acpid 事件源）→ session-power-events.c（会话确认）
#   · greeter 关机：assets/ming-greeter-power.sh
#   · 本守护只做**电量监控**与**合盖策略**，不碰上面两条。

# 与 shell / oobe / terminal / updated 共用同一个 lib 目录：<prefix>/lib/ming-os。
ming_powerd_libdir = get_option('prefix') / get_option('libdir') / 'ming-os'

# 入口脚本：装到 bindir（默认 /usr/local/bin），必须可执行。
install_data(
  'ming-powerd',
  install_dir: get_option('bindir'),
  install_mode: 'rwxr-xr-x',
)

install_data(
  'ming_powerd.py',
  install_dir: ming_powerd_libdir,
  install_mode: 'rw-r--r--',
)
install_data(
  'powerd_model.py',
  install_dir: ming_powerd_libdir,
  install_mode: 'rw-r--r--',
)

# 运行期依赖可见性。
# **缺任何一项都不是构建错误** —— 开发机上没有它们是正常的：
#   · systemctl：没有就不自动挂起，只记一行让人手动保存
#   · notify-send：没有就不弹通知，判定照常进行
#   · /sys/class/power_supply：台式机没有电池，守护照常运行且不做电量动作
ming_systemctl = find_program('systemctl', required: false)
if not ming_systemctl.found()
  warning('`systemctl` 未找到：ming-powerd 装上后能跑，但极低电量时无法自动挂起。'
          + ' （本检查不阻塞构建。）')
endif

ming_notify_send = find_program('notify-send', required: false)
if not ming_notify_send.found()
  warning('`notify-send` 未找到：ming-powerd 装上后能跑，但电量警告不会弹出来。'
          + ' （本检查不阻塞构建。）')
endif

# 纯逻辑单测不依赖任何东西 —— 显式登记，让 `meson test` 也能跑到。
# 用 discover 而不是逐个列出：新增用例不必改 meson。
py3_powerd = import('python').find_installation('python3', required: true)
test(
  'powerd-model',
  py3_powerd,
  args: ['-m', 'unittest', 'discover', '-s', 'tests', '-p', 'test_*.py'],
  workdir: meson.current_source_dir(),
  env: ['PYTHONPATH=' + meson.current_source_dir()],
  timeout: 60,
)

summary({
  'ming-powerd': 'M6-pre: battery warn/suspend + lid policy -> logind.conf.d',
  'entry': get_option('bindir') / 'ming-powerd',
  'python modules': ming_powerd_libdir / 'ming_powerd.py' + ', powerd_model.py',
  'gtk dependency': 'none (headless daemon by design)',
  'systemctl': ming_systemctl.found() ? 'found' : 'MISSING (see warning above)',
  'notify-send': ming_notify_send.found() ? 'found' : 'MISSING (see warning above)',
}, section: 'ming-powerd')
