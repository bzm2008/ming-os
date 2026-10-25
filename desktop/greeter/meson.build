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

summary({
  'ming-greeter': 'M2: greetd-ipc client + GTK4/libadwaita login UI',
  'mock greetd': 'tests/mock-greetd.py (protocol conformance, --auth-flow)',
  'greeter tests': 'test-start-session-env (P2-2 bounded payload)',
}, section: 'ming-greeter')
