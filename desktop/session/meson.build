# 职责：ming-session 的构建定义。会话总管是会话 leader：建 session bus、
#       按契约的冻结顺序拉起 settings → wm → shell → 其他组件、崩溃重启、
#       降级决策、锁屏/休眠编排，并持有 os.ming.Session1。
# 契约：docs/design/ming-desktop-ipc-summary.md（§3 启动顺序、§4 降级矩阵）
#       docs/design/ming-desktop-dbus-api.md（§2 os.ming.Session1）
# 状态：M2（main + 纯逻辑决策层 + 简化 IPC + cmocka 单测已实现；
#       M6 把简化 IPC 换成真 D-Bus，并接 xcb 就绪探测）
# 负责人：ming-session（会话总管）

session_sources = files(
  'src/main.c',
  'src/session-launch.c',
  'src/session-proc.c',
  'src/session-ipc.c',
)

ming_session = executable(
  'ming-session',
  session_sources,
  install: true,
  install_dir: get_option('bindir'),
)

# 单测：cmocka，只编纯逻辑层（session-launch.c），不链接 main/proc/ipc。
if get_option('tests')
  cmocka_dep = dependency('cmocka', version: '>= 1.1')
  test_launch = executable(
    'test-session-launch',
    files('tests/test-launch.c', 'src/session-launch.c'),
    include_directories: include_directories('src'),
    dependencies: [cmocka_dep],
    install: false,
  )
  test('session-launch', test_launch, suite: 'session', timeout: 60)
endif

summary({
  'ming-session': 'M2: launch order + D1..D4 degrade + 10s supervise + simplified IPC (D-Bus at M6)',
  'tests': get_option('tests'),
}, section: 'ming-session')
