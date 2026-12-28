# 职责：desktop/ 的顶层构建入口。subdir 顺序即落地顺序：wm → session →
#       greeter → lock → shell → terminal → oobe → updated → powerd；apps/lib 落地后再逐个加入。
#       构建方式与验证命令见 docs/build/desktop-build.md。
# 契约：docs/build/desktop-build.md
# 状态：M6 前置（wm + session + greeter + lock + shell + terminal + oobe + updated + powerd）
# 负责人：desktop 平台组（各组件负责人见 desktop/README.md 的模块地图）

project(
  'ming-desktop',
  'c',
  version: '27.0.0-rc.3',
  license: 'GPL-3.0-or-later',
  meson_version: '>= 1.1.0',
  default_options: [
    'c_std=c11',
    'warning_level=3',
    'werror=true',
    'buildtype=debugoptimized',
    'b_lto=false',
  ],
)

# 后续按落地顺序逐个放开：
#   subdir('lib')        # GTK4 共享库（替代 assets/ming-shell-common.py）
#   subdir('apps')       # settings / files / store / launcher
subdir('wm')
subdir('session')   # M2：会话 leader（启动顺序 + 降级 + 监督 + Session1 方法面）
subdir('greeter')   # M2：greetd 登录界面（greetd-ipc 客户端 + GTK4 UI）
subdir('lock')      # M2：锁屏（Session1.Lock 拉起，override-redirect 全屏）
subdir('shell')     # M3：ming-shell（单实例单进程 + 顶栏 + 就绪 IPC）
subdir('terminal')  # M4：ming-term（GTK4 + VTE 终端；与 shell 共用 <prefix>/lib/ming-os）
subdir('oobe')      # M5：ming-oobe（首次启动引导；shell 在 oobe.completed!=true 时拉起）
subdir('updated')   # M6 前置：ming-updated（更新守护；session 的 COMP_UPDATED 点名要它）
subdir('powerd')    # M6 前置：ming-powerd（电源守护；session 的 COMP_POWER 点名要它）

subdir('integration')

summary({
  'components built': 'wm, session, greeter, lock, shell, terminal, oobe, updated, powerd',
  'not yet wired': 'apps, lib',
}, section: 'ming-desktop')
