# 职责：ming-wm 的 C 单测（cmocka）。覆盖纯逻辑：geometry.c（矩形/工作区/strut/
#       尺寸约束）、ewmh.c（类型表、状态排序、_NET_SUPPORTED 原子集合）、
#       ping.c（PING 状态机）、composite.c 的纯逻辑（damage 合并/裁剪/
#       壁纸适配/帧预算/settings 键提取）与 titlebar-text.c 的纯逻辑
#       （UTF-8 解码 / Latin-1 转码 / 宽度预算截断）。
#       另有 test-monitor.c：monitor.c 的窗口→显示器归属（ming_monitor_for_rect）
#       与按屏全屏矩形（geometry_fullscreen_rect）——多显示器在 Xvfb 里无法行为
#       验证（RandR 1.5 monitor 对象不被支持），只能靠纯逻辑单测兜住。
#       这些用例**不依赖 X server**，可在任意构建机跑。
# 契约：docs/design/ming-desktop-ewmh-matrix.md §2.1/§3.0/§4.0/§5.1/§5.2/§5.3/§6.2/§7.4/§8.2/§8.3/§9/§9.4
# 状态：M1（36 条纯逻辑用例 + 标题栏文字纯逻辑 + 18 条多显示器纯逻辑）
# 负责人：ming-wm（窗口管理 + 合成，C11 + xcb，单进程）

# 纯逻辑单测：直接编译被测源文件，不链接整个 WM（避免引入 main 与 X 连接）。
# composite.c 全文件编入：非纯逻辑函数引用 xcb 库符号，链接 xcb_dep 后无害。
ming_wm_logic_sources = files(
  '../src/geometry.c',
  '../src/ewmh.c',
  '../src/ping.c',
  '../src/composite.c',
  '../src/titlebar-text.c',
)

ming_wm_tests = executable(
  'test-ewmh',
  files('test-ewmh.c') + ming_wm_logic_sources,
  include_directories: include_directories('../include'),
  # composite.c 引 xcb-render / xcb-damage / xcb-composite 符号 → 测试目标
  # 同样要链接它们（单测仍然不依赖 X server，只是符号解析）。
  # titlebar-text.c 的字形上传路径引用 FreeType/fontconfig → 一并链接；
  # 被测的纯逻辑函数（UTF-8 解码/截断）本身不调用它们。
  dependencies: [xcb_dep, xcb_render_dep, xcb_damage_dep, xcb_composite_dep,
                 cmocka_dep, freetype_dep, fontconfig_dep],
  install: false,
)

test('ewmh', ming_wm_tests, suite: 'wm', timeout: 60)

# 多显示器纯逻辑单测（DE-MING-2650 P1-7 补测）。
# 为什么要单独一个目标：Xvfb 的 RandR 不支持 1.5 的 monitor 对象
# （`xrandr --setmonitor` 静默无效、`--listmonitors` 永远 1 个），
# "右屏全屏只覆盖右屏"在容器里**无法行为验证**，纯逻辑单测是唯一手段。
# 注意：test-monitor.c 直接 #include 了 src/monitor.c 与 src/geometry.c，
# 因此**不能**再把 ming_wm_logic_sources 加进来（geometry.c 会重复定义符号）。
ming_wm_monitor_test = executable(
  'test-monitor',
  files('test-monitor.c'),
  include_directories: include_directories('../include'),
  # monitor.c 里的 ming_monitors_query 引用 xcb-randr 符号；单测不连 X server，
  # 只是符号解析需要（被测的 ming_monitor_for_rect 本身不碰 xcb）。
  dependencies: [xcb_dep, xcb_randr_dep, cmocka_dep],
  install: false,
)

test('monitor', ming_wm_monitor_test, suite: 'wm', timeout: 60)

# DE-MING-2650 P0 补测（拖动 / 点击 raise / 焦点 / 叠放序）。
# 为什么需要：MOTION_NOTIFY 与 STACK_MODE 修复前在 wm.c 里是 **0 处**，
# 即"窗口不能拖、不能点选切换、不能 raise"。这三件事的行为验证必须真 X
# server（gpuhome 停机时做不到），因此把决策逻辑抽进 src/interact.c 做纯逻辑
# 单测；另有 F 组用例读 wm.c / titlebar-text.c 的**源码文本**，断言关键调用
# 与事件掩码真的写在文件里 —— 否则把 raise 整段注释掉测试也会全绿，
# 那样的用例对本次缺陷零防护力。
ming_wm_interact_test = executable(
  'test-interact',
  files('test-interact.c', '../src/interact.c'),
  include_directories: include_directories('../include'),
  # interact.c 只用 XID 整数（不碰 xcb 连接），链接 xcb 只为常量定义。
  dependencies: [xcb_dep, cmocka_dep],
  c_args: [
    # F 组用例要读 ../src/wm.c 等源码做接线断言：把源码目录注入进去，
    # 避免把测试绑死在某个绝对路径上。
    '-DMING_WM_SRC_DIR="' + meson.current_source_dir() + '/../src"',
  ],
  install: false,
)

test('interact', ming_wm_interact_test, suite: 'wm', timeout: 60)

# DE-MING-2650 P0（降级矩阵 D1–D4，最后一个 P0）：
#   A 组：`--minimal` 内置最小 WM 模式的接管判定（契约 §4.1 D1
#         "仅 map/raise/close，无装饰无合成"）
#   B 组：`--replace` 的 ICCCM 2.8 接管握手决策（契约 §4.1 D2）与 3 次上限
#   C 组：接线不变量（读 wm.c / main.c 源码文本）—— 抓"纯逻辑对但没接上"，
#         这正是旧 `--replace` 的缺陷形态（解析了、存了、没人读）。
# 不依赖 X server。只链 minimal.c + takeover.c（纯逻辑，不碰 xcb 连接）。
ming_wm_minimal_test = executable(
  'test-minimal',
  files('test-minimal.c', '../src/minimal.c', '../src/takeover.c'),
  include_directories: include_directories('../include'),
  dependencies: [xcb_dep, cmocka_dep],
  c_args: [
    '-DMING_WM_SRC_DIR="' + meson.current_source_dir() + '/../src"',
  ],
  install: false,
)

test('minimal', ming_wm_minimal_test, suite: 'wm', timeout: 60)

# DE-MING-2650 P0（"strut 从未被收集"）的验收用例。
# 缺陷形态：解析（geometry_parse_strut_partial）与扣减（geometry_workarea）
# 都在、都有单测，但**没人收集** —— wm.c 里恒为 `geometry_workarea(..., NULL, 0u)`，
# 于是 strut 分支一次都没被执行，而 test-ewmh.c 的 workarea 用例照样全绿
# （那些用例直接喂 struts 数组，绕过了"谁来收集"这一层）。本目标补的是这一层：
#   A/B 单个与多 strut 的扣减、同侧取 max、超屏钳制、畸形值忽略
#   C   **OR 窗口**的 strut 必须能收到（候选是 root 子树 ∪ clients 的并集）
#   D   多显示器 partial 的 start/end 跨度归属
#   E   接线不变量（读 wm.c 源码文本）—— 抓"纯逻辑对但没接上"
# 注意：test-strut.c **不** #include 任何 .c（与 test-monitor.c 相反），
# 它链接 strut.c + geometry.c，所以这两个源文件必须挂在这里；
# 也不复用 ming_wm_logic_sources（那会带进 ewmh/ping/composite/titlebar-text
# 以及 FreeType/fontconfig/xcb-render 依赖，本目标一个都不需要）。
# 不依赖 X server：strut.c/geometry.c 里 0 处 xcb 调用，链接 xcb 只为类型与常量。
ming_wm_strut_test = executable(
  'test-strut',
  files('test-strut.c', '../src/strut.c', '../src/geometry.c'),
  include_directories: include_directories('../include'),
  dependencies: [xcb_dep, cmocka_dep],
  c_args: [
    # E 组用例要读 ../src/wm.c 源码做接线断言：把源码目录注入进去，
    # 避免把测试绑死在某个绝对路径上（同 test-interact / test-minimal）。
    '-DMING_WM_SRC_DIR="' + meson.current_source_dir() + '/../src"',
  ],
  install: false,
)

test('strut', ming_wm_strut_test, suite: 'wm', timeout: 60)

# _NET_SHOWING_DESKTOP 状态机的验收用例。
# 缺陷形态：`bool showing_desktop;` 声明了、读了、写进 root 属性了，但**全仓
# 没有一处写它**，也没有 ClientMessage 分支 → 属性恒 0 → shell 侧
# ShowDesktop() 只能报 Unavailable（dbus-api §1.4 错误列）。
#   A data.l[0] 的 0/1/畸形值解析（显式设置，不是取反）
#   B 状态机：进入/退出/幂等/全屏拒绝进入但允许退出
#   C 谁被隐藏：dock 与桌面**必须豁免**、SKIP_TASKBAR/全屏/未 mapped 不藏、
#     显示桌面期间新 map 的窗口要藏、空列表
#   D 隐藏名单与**恢复顺序**（契约 §2.9：退出必须恢复进入前的叠放顺序）
#   E 接线不变量（读 wm.c / composite.c 源码文本）—— 抓"纯逻辑对但没接上"，
#     这正是本缺陷的形态（字段有、读它的有、写它的没有）
# 注意：与 test-strut.c 一样**不** #include 任何 .c，只链接 showing-desktop.c，
# 所以不需要 xcb-render/composite/damage/FreeType 那一串依赖。
# 不依赖 X server：showing-desktop.c 里 0 处 xcb 调用，链接 xcb 只为类型与常量。
ming_wm_showing_desktop_test = executable(
  'test-showing-desktop',
  files('test-showing-desktop.c', '../src/showing-desktop.c'),
  include_directories: include_directories('../include'),
  dependencies: [xcb_dep, cmocka_dep],
  c_args: [
    # E 组用例要读 ../src/wm.c 与 ../src/composite.c 做接线断言。
    '-DMING_WM_SRC_DIR="' + meson.current_source_dir() + '/../src"',
  ],
  install: false,
)

test('showing-desktop', ming_wm_showing_desktop_test, suite: 'wm', timeout: 60)

# M7（契约「是」级功能）：窗口吸附/平铺的验收用例。
# 缺陷形态：契约把 `window.snap_left/<Super>Left` 与 `snap_right/<Super>Right`
# 标为**「是」级**（必须实现），但实现前 src/ 里 grep `tile`/`snap` 全空 ——
# 一条都没有。对小白来说这是最关键的缺失：拖到屏幕边缘自动半屏是现代桌面的
# 基本手势，不会这个的人会一直用"最大化/还原"两个按钮反复切。
#   A 组：指针位置 → 吸附区域（四边、四角优先、边距边界、退化 workarea）
#   B 组：吸附区域 → 目标几何（半屏/四分之一、奇数对半分不留缝、还原居中）
#   C 组：语义与状态位（EWMH MAXIMIZED_*、BOTTOM=还原、拖动解除阈值）
#   D 组：接线不变量（读 wm.c 源码文本）—— 抓"纯逻辑对但没接上"，
#         这正是本项目反复出现的缺陷形态（strut 收集、ShowDesktop、B19 迁移、
#         oobe 没 subdir）。没有 D 组，把 wm.c 里那行调用删掉 A/B/C 照样全绿。
# 与 test-strut.c 一样**不** #include 任何 .c，只链接 snap.c；
# snap.c 里 0 处 xcb 调用，链接 xcb 只为类型与常量。
ming_wm_snap_test = executable(
  'test-snap',
  files('test-snap.c', '../src/snap.c'),
  include_directories: include_directories('../include'),
  dependencies: [xcb_dep, cmocka_dep],
  c_args: [
    # D 组用例要读 ../src/wm.c 与 ../meson.build 做接线断言。
    '-DMING_WM_SRC_DIR="' + meson.current_source_dir() + '/../src"',
  ],
  install: false,
)

test('snap', ming_wm_snap_test, suite: 'wm', timeout: 60)

# 键盘快捷键（窗口吸附）的接线不变量。为什么需要它：snap.c 的纯逻辑与
# apply_snap() 都在，拖动吸附也在真 X 上验过，但整个 src/ 里一条键盘 grab
# 都没有 —— `<Super>Left` 被原样发给应用。test-snap.c 覆盖不到这层（它直接
# 喂 zone），所以单独一个目标只测"接线"。
# 只读 wm.c 源码文本，不链接任何被测源文件，也不依赖 X server。
ming_wm_keybind_test = executable(
  'test-keybind',
  files('test-keybind.c'),
  dependencies: [cmocka_dep],
  c_args: [
    '-DMING_WM_SRC_DIR="' + meson.current_source_dir() + '/../src"',
  ],
  install: false,
)

test('keybind', ming_wm_keybind_test, suite: 'wm', timeout: 60)

# 窗口循环（Alt+Tab）与工作区切换。
# 缺陷形态：契约 `:490`/`:491`/`:498` 三条标「是」级，实现前全仓
# `MING_KEYSYM_TAB` 0 处、`switch_workspace` 0 处 ——
# **而顶栏一直在显示「工作区 1」**（panel.py 硬编码），是"界面对用户撒谎"的又一例。
# 与 test-snap 同样只链接被测纯逻辑（cycle.c 里 0 处 xcb），
# 外加 E 组读 wm.c 源码做接线断言（纯逻辑对但没接上，是本项目反复踩的坑）。
ming_wm_cycle_test = executable(
  'test-cycle',
  files('test-cycle.c', '../src/cycle.c'),
  include_directories: include_directories('../include'),
  dependencies: [cmocka_dep],
  c_args: [
    '-DMING_WM_SRC_DIR="' + meson.current_source_dir() + '/../src"',
  ],
  install: false,
)

test('cycle', ming_wm_cycle_test, suite: 'wm', timeout: 60)

# 裸 <Super> 轻点手势（契约 `:467` launcher.toggle）。superkey.c 里 0 处 xcb，
# 同样只链接被测纯逻辑；C 组读 wm.c 源码做接线断言。
ming_wm_superkey_test = executable(
  'test-superkey',
  files('test-superkey.c', '../src/superkey.c'),
  include_directories: include_directories('../include'),
  dependencies: [cmocka_dep],
  c_args: [
    '-DMING_WM_SRC_DIR="' + meson.current_source_dir() + '/../src"',
  ],
  install: false,
)

test('superkey', ming_wm_superkey_test, suite: 'wm', timeout: 60)

# `_NET_WM_CM_S0` 选择所有权申请决策（EWMH §「Compositing Manager」）。
# cm_selection.c 里 0 处 xcb（参数全是整数），只链接被测纯逻辑；
# D 组读 wm.c 源码做接线断言 —— 防的是"判断逻辑对但 wm.c 没用它"。
ming_wm_cm_selection_test = executable(
  'test-cm_selection',
  files('test-cm_selection.c', '../src/cm_selection.c'),
  include_directories: include_directories('../include'),
  dependencies: [cmocka_dep],
  c_args: [
    '-DMING_WM_SRC_DIR="' + meson.current_source_dir() + '/../src"',
  ],
  install: false,
)

test('cm_selection', ming_wm_cm_selection_test, suite: 'wm', timeout: 60)

ming_wm_last_active_test = executable(
  'test-last-active',
  files('test-last-active.c', '../src/wm-settings-state.c'),
  include_directories: include_directories('../include'),
  dependencies: [cmocka_dep],
  c_args: [
    '-DMING_WM_SRC_DIR="' + meson.current_source_dir() + '/../src"',
  ],
  install: false,
)

test('last-active', ming_wm_last_active_test, suite: 'wm', timeout: 60)

# Only the non-installed Xvfb fixture links this test identity predicate.
if xcb_res_dep.found() and host_machine.system() == 'linux'
  executable(
    'agent-focus-fixture', ming_wm_sources + files('agent-peer-fixture.c'),
    include_directories: ming_wm_inc,
    dependencies: ming_wm_deps,
    c_args: wm_flags,
    link_args: ['-Wl,--wrap=ming_verified_agent_pid'],
    install: false,
  )
endif

window_motion_test = executable(
  'test-window-motion', 'test-window-motion.c',
  include_directories: include_directories('../include'),
  install: false,
)
test('window-motion', window_motion_test, suite: 'wm', timeout: 15)

window_damage_test = executable(
  'test-window-damage', 'test-window-damage.c',
  include_directories: include_directories('../include'),
  install: false,
)
test('window-damage', window_damage_test, suite: 'wm', timeout: 15)

pointer_drag_test = executable(
  'test-pointer-drag', 'test-pointer-drag.c',
  include_directories: include_directories('../include'),
  install: false,
)
test('pointer-drag', pointer_drag_test, suite: 'wm', timeout: 15)
