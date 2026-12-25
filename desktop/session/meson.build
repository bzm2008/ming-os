# 职责：ming-session 的构建定义。会话总管是会话 leader：建 session bus、
#       按契约的冻结顺序拉起 settings → wm → shell → 其他组件、崩溃重启、
#       降级决策、锁屏/休眠编排，并持有 os.ming.Session1。
# 契约：docs/design/ming-desktop-ipc-summary.md（§3 启动顺序、§4 降级矩阵）
#       docs/design/ming-desktop-dbus-api.md（§2 os.ming.Session1）
# 状态：P0 修复（de-ming-2650：就绪探测恒真 → 真实判据）
#       就绪判据分两层：session-probe.c 纯逻辑（可单测）、
#       session-probe-live.c 真实资源探测（xcb / unix socket）。
#       startup_apps 阶段实现 XDG Autostart：session-autostart.c 纯逻辑（可单测）
#       + session-autostart-run.c 目录扫描与 fork/exec。
# 负责人：ming-session（会话总管）

# WM 就绪判据需要 xcb 读 _NET_SUPPORTING_WM_CHECK。缺 libxcb 时构建仍然
# 通过，wm 探测在运行期退化为存活 settle（并在日志里明说）。
session_xcb_dep = dependency('xcb', version: '>= 1.13', required: false)

# B20：session.json 的 displays[] 要求"RandR 输出名"（契约 §4.1）。有 libxcb-randr
# 就按输出逐个采（eDP-1 / HDMI-1 …）；没有则退化为单个 "x11" 条目并在会话日志里
# 如实说明 —— 绝不假装自己拿到了真名字。
session_xcb_randr_dep = dependency('xcb-randr', version: '>= 1.13', required: false)

# B22（合盖不锁屏）：logind 的 `HandleLidSwitch=lock` 动作是**发 Lock 信号**
# 到会话的 system bus 对象，会话侧必须订阅它才叫"锁屏"。
# 订阅信号只能用真正的总线客户端 —— dbus-send 发一次就退出，订阅不了。
# 这里选 sd-bus（libsystemd）：只要 sd_bus_process() 在主循环里非阻塞轮询，
# 不需要把 glib 的 GMainContext 嵌进会话主循环。
# 缺 libsystemd（容器/CI/最小镜像）→ session-logind.c 退化成桩，
# 构建照样通过，合盖锁屏停用并记一条日志，会话其它部分不受影响。
session_sdbus_dep = dependency('libsystemd', version: '>= 240', required: false)

session_sources = files(
  'src/main.c',
  'src/session-launch.c',
  'src/session-proc.c',
  'src/session-probe.c',
  'src/session-probe-live.c',
  'src/session-ipc.c',
  'src/session-confirm.c',
  'src/session-autostart.c',
  'src/session-autostart-run.c',
  'src/session-lifecycle.c',
  'src/session-peers.c',
  # 空闲检测 / 自动锁屏 / 息屏（de-ming-2650 P0）：
  #   session-idle.c     纯逻辑（策略：idle 秒数 + 设置 → 动作；可离线单测）
  #   session-idle-x11.c X 薄层（空闲秒数 / DPMS / 全屏窗口 / 背光）
  # 缺 libxcb 时 session-idle-x11.c 整体退化为"不可用"，接口签名不变，
  # main.c 不需要 #ifdef（降级路径只有一条，且只记一次日志）。
  'src/session-idle.c',
  'src/session-idle-x11.c',
  # 降级状态机（de-ming-2650 P0：降级矩阵 D1–D4 的最后一个 P0）：
  #   session-degrade.c  纯逻辑（崩溃窗口期 / degraded_until 到期重试 /
  #                      degraded.json 序列化）+ 一小段文件层（原子写）
  # 修复：旧 session-launch.c:154 对已降级组件返回 SUPERVISE_GIVE_UP
  # → 永不重试，违反契约 §4.2 规则 4"每 60s 尝试一次自动恢复"。
  'src/session-degrade.c',
  # 合盖 / 电源键 / 睡眠（de-ming-2650 B22）：
  #   session-power-events.c 纯逻辑（信号 + 状态 → 动作；幂等；失败兜底；
  #                          电源键四档；零 D-Bus 依赖，可离线单测）
  #   session-logind.c       D-Bus 适配层（全项目唯一 include sd-bus.h 的文件；
  #                          只搬信号、只做 Session.Lock()，不做决策）
  'src/session-power-events.c',
  'src/session-logind.c',
  # 会话恢复（de-ming-2650 B20：session.json 从未被写 / COMP_RESTORE 是 no-op）：
  #   session-restore.c 纯逻辑（契约 §4.1 字段集 / §4.2 恢复规则 /
  #                     §4.3 写入时机与原子性）+ 一小段文件层（原子写 rename）
  # 崩溃判定 = saved_reason + 正常收尾标记（session.alive，实现细节非字段）。
  'src/session-restore.c',
  # 输入法框架 → 会话环境变量（de-ming-2650 P0：中文用户打不了字）：
  #   session-ime.c 纯逻辑（im_module 归一化 + 变量表 + 写进进程环境）。
  # 旧链路 .xinputrc + im-config 换栈后无人读，GTK/Qt 拿不到 GTK_IM_MODULE，
  # 于是 fcitx5 被拉起却没有任何应用连得上它。
  'src/session-ime.c',
  # 读屏启停决策（契约 :271 `care.read_aloud`）：
  #   session-read-aloud.c 纯逻辑（设置 × orca 存在性 → 拉起/跳过/缺装）。
  # 在此之前会话侧**一处引用都没有** —— 设置界面检测 orca、置灰开关、
  # 显示安装命令全做对了，但装好 orca 打开开关什么都不会发生。
  'src/session-read-aloud.c',
  'src/session-settings.c',
  'src/session-input.c',
)

session_cargs = []
if session_xcb_dep.found()
  session_cargs += '-DMING_HAVE_XCB'
endif
if session_sdbus_dep.found()
  session_cargs += '-DMING_HAVE_SDBUS'
endif
if session_xcb_randr_dep.found()
  session_cargs += '-DMING_HAVE_XCB_RANDR'
endif

ming_session = executable(
  'ming-session',
  session_sources,
  c_args: session_cargs,
  dependencies: [session_xcb_dep, session_xcb_randr_dep, session_sdbus_dep],
  install: true,
  install_dir: get_option('bindir'),
)

# 单测：cmocka。链接纯逻辑层（session-launch.c + session-probe.c），
# 不链接 main/proc/live/ipc —— 用例不依赖真进程、不依赖 X server。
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

  test_probe = executable(
    'test-session-probe',
    files('tests/test-probe.c', 'src/session-probe.c', 'src/session-launch.c'),
    include_directories: include_directories('src'),
    dependencies: [cmocka_dep],
    install: false,
  )
  test('session-probe', test_probe, suite: 'session', timeout: 60)

  # XDG Autostart 纯逻辑：解析 / 字段码 / Hidden / OnlyShowIn / NotShowIn /
  # TryExec / X-GNOME-Autostart-enabled。不读文件、不 fork、不依赖 X。
  test_autostart = executable(
    'test-session-autostart',
    files('tests/test-autostart.c', 'src/session-autostart.c'),
    include_directories: include_directories('src'),
    dependencies: [cmocka_dep],
    install: false,
  )
  test('session-autostart', test_autostart, suite: 'session', timeout: 60)

  # 输入法环境变量纯逻辑：im_module 归一化（fcitx5/ibus/none + 回退）/
  # 变量表（fcitx5 → 值 fcitx；XMODIFIERS 带 @im= 前缀）/ cap 边界 /
  # apply 真写进进程环境 / none 时 unset 旧值。零 X、零 dbus。
  test_ime = executable(
    'test-session-ime',
    files('tests/test-ime.c', 'src/session-ime.c'),
    include_directories: include_directories('src'),
    dependencies: [cmocka_dep],
    install: false,
  )
  test('session-ime', test_ime, suite: 'session', timeout: 60)

  # 读屏启停决策纯逻辑（契约 :271 `care.read_aloud`）：
  # 设置 × orca 存在性四象限 / 日志事件名互不相同且钉死字面值 /
  # 非法强转不返回 NULL / should_spawn 只在 RUN 时真。零 X、零 dbus。
  #
  # 这一条存在的原因是：设置界面早就做对了（检测 orca、置灰、显示安装命令），
  # 但会话侧**一处引用都没有** —— 用户装好 orca 打开开关什么都不会发生。
  # 纯逻辑先钉住，I/O 两半（读 settings / 扫 PATH）在 main.c。
  test_read_aloud = executable(
    'test-session-read-aloud',
    files('tests/test-read-aloud.c', 'src/session-read-aloud.c'),
    include_directories: include_directories('src'),
    dependencies: [cmocka_dep],
    install: false,
  )
  test('session-read-aloud', test_read_aloud, suite: 'session', timeout: 60)

  test_session_settings = executable(
    'test-session-settings',
    files('tests/test-session-settings.c', 'src/session-settings.c'),
    include_directories: include_directories('src'),
    install: false,
  )
  test('session-settings', test_session_settings, suite: 'session', timeout: 60)

  test_session_input = executable(
    'test-session-input',
    files('tests/test-session-input.c', 'src/session-input.c', 'src/session-settings.c'),
    include_directories: include_directories('src'),
    install: false,
  )
  test('session-input', test_session_input, suite: 'session', timeout: 60)

  # 生命周期决策纯逻辑（de-ming-2650 的三条 P1）：
  #   缺陷 1 hibernate 后端顺序（logind → sysfs-disk → Failed）
  #   缺陷 2 logout 停止顺序（先 stop_all_children 再置退出标志）
  #   缺陷 2b 进程组信号目标（-pgid，永不 -1）
  #   缺陷 3 帧读取超时（socketpair 实测，不依赖真组件）
  # 只链 session-lifecycle.c + session-ipc.c（后者只做帧编解码，
  # 不需要 logind/X/真组件）。
  test_lifecycle = executable(
    'test-session-lifecycle',
    files('tests/test-lifecycle.c', 'src/session-lifecycle.c',
          'src/session-ipc.c'),
    include_directories: include_directories('src'),
    dependencies: [cmocka_dep],
    # 源码契约用例要读 src/main.c 的文本（见 test-lifecycle.c 的说明）：
    # 注入源码目录，避免依赖测试二进制的 CWD。
    c_args: ['-DMING_SESSION_SRC_DIR="' + meson.current_source_dir() / 'src' + '"'],
    install: false,
  )
  test('session-lifecycle', test_lifecycle, suite: 'session', timeout: 60)

  # 契约 §0.5 会话内调用方识别（allowed-peers PID 集合）：
  #   集合增删 / 序列化格式 / 解析往返 / 空集合 / 畸形输入 / 越界 pid /
  #   容量上限 / uid+pid 双条件判定 / allowed-peers 文件原子写与读回。
  # 只链 session-peers.c（纯逻辑 + 文件层；不碰 socket / SO_PEERCRED /
  # getuid() 的具体取值，uid 与 pid 都由用例显式传入）。
  test_peers = executable(
    'test-session-peers',
    files('tests/test-peers.c', 'src/session-peers.c'),
    include_directories: include_directories('src'),
    dependencies: [cmocka_dep],
    install: false,
  )
  test('session-peers', test_peers, suite: 'session', timeout: 60)

  # 空闲检测 / 自动锁屏 / 息屏的纯逻辑（de-ming-2650 P0）：
  #   ming_idle_decide() 的边界（各级阈值差 1 秒 / 刚好达到）、
  #   多阈值同时满足取最严重、inhibited 语义（压制 DIM/BLANK/SUSPEND
  #   但**不**压制 LOCK）、0=禁用该级、动作等级比较（幂等：只在升级时执行）、
  #   显示器通道与系统通道正交、设置默认值与归一化、零依赖 JSON 取值。
  # 只链 session-idle.c —— 不链 session-idle-x11.c（那需要真 X server）。
  # 降级状态机纯逻辑（de-ming-2650 P0）：
  #   崩溃计数与"连续 3 次 → D1"的**窗口期**（60s 内的相邻崩溃才算连续）、
  #   降级态的设置/到期/重试/清除、RestartComponent 的无条件强制重试、
  #   degraded.json 的序列化/解析/原子写。
  # 只链 session-degrade.c —— 不碰真进程、不碰 X server。
  test_degrade = executable(
    'test-session-degrade',
    files('tests/test-degrade.c', 'src/session-degrade.c'),
    include_directories: include_directories('src'),
    dependencies: [cmocka_dep],
    install: false,
  )
  test('session-degrade', test_degrade, suite: 'session', timeout: 60)

  test_idle = executable(
    'test-session-idle',
    files('tests/test-idle.c', 'src/session-idle.c'),
    include_directories: include_directories('src'),
    dependencies: [cmocka_dep],
    install: false,
  )
  test('session-idle', test_idle, suite: 'session', timeout: 60)

  # 合盖 / 电源键 / 睡眠的纯逻辑（de-ming-2650 B22）：
  #   Lock 信号 → LOCK；PrepareForSleep(true) → LOCK（受 lock_on_suspend 控制）；
  #   PrepareForSleep(false) → NONE（唤醒不锁）；未知信号 → 忽略；
  #   重复信号 → 幂等（suppressed++，不重复 spawn 锁屏）；
  #   锁屏失败 → D13 loginctl 兜底 + 清幂等标记（可重试）；
  #   D-Bus 不可用 → 动作恒为 NONE 但状态机其它部分照常；
  #   电源键四档 + ask 在 shell 不可用时降级为 NONE（绝不误关机）。
  # 只链 session-power-events.c —— 不链 session-logind.c（那需要真 system bus）。
  test_power_events = executable(
    'test-session-power-events',
    files('tests/test-power-events.c', 'src/session-power-events.c'),
    include_directories: include_directories('src'),
    dependencies: [cmocka_dep],
    install: false,
  )
  test('session-power-events', test_power_events, suite: 'session', timeout: 60)

  # 会话恢复的纯逻辑（de-ming-2650 B20 + B23 的可测部分）：
  #   session.json 的结构与序列化/解析往返、畸形/空/超大输入、
  #   saved_reason 五种取值、崩溃判定（crash / 非法值 / 无收尾标记 / 陈旧）、
  #   §4.2 恢复规则（restore_apps / 7 天 / crash 提示）、
  #   §4.3 写入时机（必须先写后停）、原子写（.tmp + rename）往返、
  #   256 KB 上限的丢弃策略、app_id → .desktop 映射与安全性、
  #   PR_SET_PDEATHSIG 的调用条件（linux && 子进程 && 父进程单线程）、
  #   wm 的 --replace 接管决策（B23）。
  # 只链 session-restore.c + session-launch.c + session-lifecycle.c ——
  # 不链 main/proc/live/ipc：用例不依赖 X、不依赖真进程、不依赖时钟。
  test_restore = executable(
    'test-session-restore',
    files('tests/test-restore.c', 'src/session-restore.c',
          'src/session-launch.c', 'src/session-lifecycle.c'),
    include_directories: include_directories('src'),
    dependencies: [cmocka_dep],
    c_args: ['-DMING_SESSION_SRC_DIR="' + meson.current_source_dir() / 'src' + '"'],
    install: false,
  )
  test('session-restore', test_restore, suite: 'session', timeout: 60)

  # ⚠️ 这个测试**真的 fork**（本文件里唯一一个）——它抓的是纯逻辑单测永远
  # 抓不到的缺陷：
  #
  #   session-proc.c 的父死子亡竞态复核曾经写成
  #       const pid_t parent_pid_before = getppid();   // ← 记的是"祖父"
  #   而子进程里 getppid() 等于**会话自己**，两者按定义永不相等 →
  #   ming_child_parent_gone() 恒 true → **每个子进程在 exec 前 _exit(125)**。
  #
  #   后果：ming-session 是 M2 的会话 leader，负责拉起 settings / wm / shell /
  #   store / updated / notifications / input-method / audio / power / oobe ——
  #   一次启动日志 15 条全部 "exited with 125"，**一个组件都起不来**，
  #   整个桌面不可能工作。而当时 227 条 session 单测全绿，
  #   因为错的是**传进函数的参数**，不是函数本身。
  #
  # ⇒ 所以这里链上真实现 session-proc.c，用 /bin/sh 当被测组件跑真 fork。
  #   断言"退出码 == 0"，同时排除 125（误杀）与 127（exec 失败）。
  test_proc_fork = executable(
    'test-session-proc-fork',
    files('tests/test-proc-fork.c', 'src/session-proc.c',
          'src/session-probe.c', 'src/session-probe-live.c',
          'src/session-ipc.c',      # probe-live 的 IPC ping 用它的帧编解码
          'src/session-launch.c', 'src/session-lifecycle.c'),
    include_directories: include_directories('src'),
    dependencies: [cmocka_dep, session_xcb_dep],
    install: false,
  )
  test('session-proc-fork', test_proc_fork, suite: 'session', timeout: 120)
endif

summary({
  'ming-session': 'P0: real ready probes (xcb WM check / IPC ping / settle) + D1..D4 degrade + 10s supervise + simplified IPC (D-Bus at M6)',
  'startup_apps': 'XDG Autostart (/etc/xdg/autostart + $XDG_CONFIG_HOME/autostart; Type/Exec/TryExec/Hidden/OnlyShowIn/NotShowIn/X-GNOME-Autostart-*)',
  'caller identification': 'contract §0.5: uid AND pid-in-allowed-peers (0600, atomic write); token is M3/M5, see TOKEN-DESIGN.md',
  'idle/lock/blank': 'contract §1.9/§1.10/§2.5: idle_dim 300 / idle_sleep_display 600 / idle_suspend 1800 / lock_timeout 300; strategy (session-idle.c, unit-tested) split from X queries (session-idle-x11.c: MIT-SCREEN-SAVER idle, DPMS, fullscreen-inhibit)',
  'wm probe backend': session_xcb_dep.found() ? 'xcb (_NET_SUPPORTING_WM_CHECK)' : 'settle fallback (no libxcb)',
  'degrade D1..D4': 'session-degrade.c: crash window (60s, 3 consecutive -> D1) + degraded_until retry every 60s + degraded.json (atomic, 0600) + RestartComponent force-clear (§4.2 rules 3/4)',
  'lid/power/sleep (B22)': 'logind Session.Lock signal -> do_lock() (contract §7.2; HandleLidSwitch=lock already set in modules/01_base.sh); PrepareForSleep(true) -> lock; lock failure -> D13 loginctl fallback; policy in session-power-events.c (unit-tested), sd-bus in session-logind.c',
  'logind backend': session_sdbus_dep.found() ? 'sd-bus (libsystemd, system bus)' : 'disabled (no libsystemd) — lid-lock unavailable, IPC Session1.Lock() still works',
  'session restore (B20)': 'session-restore.c: session.json (schema §4.1) write before stop + atomic rename (0600) + read/crash verdict (saved_reason + clean-exit mark + 7-day staleness) + restore plan (§4.2); snapshot every 5 min on window-set change',
  'parent-death binding (B23)': 'ming_spawn: prctl(PR_SET_PDEATHSIG, SIGTERM) in the child (linux && in_child && single-threaded parent, unit-tested) + wm launched with --replace when a WM already exists / on EXIT_ALREADY_WM',
  'tests': get_option('tests'),
}, section: 'ming-session')

if get_option('tests')
  test('session-confirm', executable('test-session-confirm',
    files('tests/test-confirm.c', 'src/session-confirm.c'),
    include_directories: include_directories('src'), install: false))
endif
