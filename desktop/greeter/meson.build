# 职责：ming-greeter（greetd 的 GTK4 登录界面）构建定义。它作为 greetd 的
#       greeter 进程被拉起，通过 greetd 的 IPC socket 提交认证，成功后 greetd
#       启动 ming-session。注意：greeter 运行在**没有 X/Wayland 会话**的环境，
#       需要自己起一个最小合成后端（或直接用 GTK4 的 headless/drm 后端）。
# 契约：docs/design/ming-desktop-ipc-summary.md（§1 greetd 段、§6 总线与套接字）
# 状态：M2（greetd-ipc 客户端 + GTK4/libadwaita UI 已实现；
#       容器里用 tests/mock-greetd.py 验证协议）
# 负责人：ming-greeter（登录界面）

gtk4_dep = dependency('gtk4', version: '>= 4.10')
adwaita_dep = dependency('libadwaita-1', version: '>= 1.2')

greeter_sources = files(
  'src/main.c',
  'src/greeter-ipc.c',
  'src/greeter-power.c',
  'src/greeter-auto-login.c',
)

ming_greeter = executable(
  'ming-greeter',
  greeter_sources,
  dependencies: [gtk4_dep, adwaita_dep],
  # GTK4/GLib 头文件自身不是 pedantic-clean 的（gdkdmabufformats.h 的多余分号），
  # 只对包含系统头的本目标关 pedantic；-Wall -Wextra -Werror 全部保留。
  c_args: ['-Wno-pedantic'],
  install: true,
  install_dir: get_option('libexecdir'),
)

# P2-2 回归测试：greetd_start_session 的 payload 拼装必须是有界累加，
# 超长 env（200+ 变量）要干净失败而不是 size_t 下溢后越界写。
test_start_session_env = executable(
  'test-start-session-env',
  files('tests/test-start-session-env.c', 'src/greeter-ipc.c'),
  include_directories: include_directories('src'),
  dependencies: [dependency('threads')],
  c_args: ['-Wno-pedantic'],
  install: false,
)

test('greeter-start-session-env', test_start_session_env,
     suite: 'greeter', timeout: 120)

# 关机/重启按钮回归测试：请求路径构造、errno 失败分类、目录安全性、状态机、
# 原子写（.tmp + rename，不留半截文件）。
# 与 test-start-session-env 的关键差别：greeter-power.c **不依赖 GTK/GLib**，
# 所以这个目标在 macOS 上也能真编译真运行（deb-cross-check 亦可通过），
# 不像 main.c 那样受 glibconfig.h 缺失的打包限制拖累。
# 因为它不含系统头，所以**不需要** -Wno-pedantic —— 让 warning_level=3 +
# werror=true 全量生效（已实测 pedantic-clean）。
test_greeter_power = executable(
  'test-greeter-power',
  files('tests/test-greeter-power.c', 'src/greeter-power.c'),
  include_directories: include_directories('src'),
  install: false,
)

test('greeter-power-request', test_greeter_power,
     suite: 'greeter', timeout: 60)

test_auto_login = executable(
  'test-auto-login',
  files('tests/test-auto-login.c', 'src/greeter-auto-login.c'),
  include_directories: include_directories('src'),
  install: false,
)
test('greeter-auto-login', test_auto_login, suite: 'greeter', timeout: 60)

summary({
  'ming-greeter': 'M2: greetd-ipc client + GTK4/libadwaita login UI',
  'mock greetd': 'tests/mock-greetd.py (protocol conformance, --auth-flow)',
  'greeter tests': 'test-start-session-env (P2-2 bounded payload); '
                   + 'test-greeter-power (shutdown/reboot request, no GTK)',
}, section: 'ming-greeter')
