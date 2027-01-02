# 职责：ming-wm 的构建定义（作为 desktop/ 顶层项目的 subdir 被包含）。
# 契约：docs/build/desktop-build.md
# 状态：M1 —— 9 个源文件（P1-7 加入 monitor.c 多显示器）
# 负责人：ming-wm（窗口管理 + 合成，C11 + xcb，单进程）

# 注意：这里不调用 project()。顶层 desktop/meson.build 已经声明了 C11 /
# warning_level=3 / werror=true，子目录只负责列出目标。
# 想单独构建 wm 时用：meson setup build-wm desktop（见 README）。

# 依赖集合（Debian 包见 docs/build/desktop-build.md）：
#   xcb         → libxcb1-dev
#   xcb-render  → libxcb-render0-dev（合成器）
#   xcb-composite/xcb-damage → 合成器窗口捕获
#   freetype2   → libfreetype-dev（标题栏字形栅格化）
#   fontconfig  → libfontconfig1-dev（选中文/回退字体）
# 刻意不引入 xcb-icccm：WM_CLASS/WM_HINTS 直接读属性，保持最小依赖。
# 刻意不引入 Xft/Pango：合成器是纯 xcb，Xft 会把 Xlib 拖进来（且不支持
# 我们要的 glyphset 精细控制）。FreeType + fontconfig 是最小可行组合。
xcb_dep = dependency('xcb', version: '>= 1.13')
xcb_res_dep = dependency('xcb-res', version: '>= 1.13', required: false)
wm_flags = []
if xcb_res_dep.found()
  wm_flags += ['-DMING_HAVE_XCB_RES=1']
endif
# RandR 1.5（P1-7 多显示器）：get_monitors 需要 1.5 请求，但客户端库 1.12+
# 就带这些绑定。required: true —— 多显示器是契约 §8.3/§9 的硬要求，
# 缺库时宁可构建失败，也不要静默退化成"整个 screen 一块屏"。
xcb_randr_dep = dependency('xcb-randr', version: '>= 1.12')
xcb_render_dep = dependency('xcb-render', version: '>= 1.13', required: false)
xcb_composite_dep = dependency('xcb-composite', version: '>= 1.13', required: false)
xcb_damage_dep = dependency('xcb-damage', version: '>= 1.13', required: false)

# 标题栏文字依赖。required: true —— 自研桌面必须有中文标题，缺依赖时
# 应当构建失败而不是静默产出一个"永远没有标题"的 WM。
freetype_dep = dependency('freetype2', version: '>= 2.8')
fontconfig_dep = dependency('fontconfig', version: '>= 2.11')

# include/ 下的公共头给 wm 自己和其他组件（session 需要读 _NET_*）共用。
ming_wm_inc = include_directories('include')

# M1 垂直切片：全部 8 个源文件纳入编译。
ming_wm_sources = files(
  'src/main.c',
  'src/wm.c',
  'src/composite.c',
  'src/geometry.c',
  'src/ewmh.c',
  'src/input.c',
  'src/ping.c',
  'src/titlebar-text.c',
  'src/jade.c',
  'src/agent-focus.c',
  'src/agent-identity.c',
  'src/monitor.c',
  # DE-MING-2650 P0：拖动 / 点击命中 / 焦点 / 叠放序的纯逻辑（无 xcb 连接，
  # 与 wm.c 一起编进 ming-wm，同时被 tests/test-interact.c 单测）。
  'src/interact.c',
  # DE-MING-2650 P0（降级矩阵 D1–D4，最后一个 P0）：
  #   minimal.c  `--minimal` 内置最小 WM 模式的接管判定（契约 §4.1 D1）
  #   takeover.c `--replace` 的 ICCCM 2.8 接管握手决策（契约 §4.1 D2）
  # 两者都是纯逻辑（不碰 xcb 连接），与 wm.c 一起编进 ming-wm，
  # 同时被 tests/test-minimal.c 单测。
  'src/minimal.c',
  'src/takeover.c',
  # DE-MING-2650 P0：_NET_WM_STRUT(_PARTIAL) 的收集与汇总（纯逻辑，无 xcb 连接）。
  # 缺陷形态：wm.c 算 workarea 时传 struts=NULL/count=0，dock 与顶栏的 strut
  # 从未被收集 → 最大化窗口盖住它们。解析与扣减函数早就存在，缺的就是这一层。
  # 与 wm.c 一起编进 ming-wm，同时被 tests/test-strut.c 单测。
  'src/strut.c',
  # _NET_SHOWING_DESKTOP 的状态机（纯逻辑，无 xcb 连接）。
  # 缺陷形态：wm.c 里 `showing_desktop` 只有声明与读取，**没有一处赋值**，
  # 也没有 ClientMessage 分支 → 属性恒 0 → shell 侧 ShowDesktop() 只能报
  # Unavailable。契约 §2.9 要求的效果是"合成器不绘制"（**不是** unmap）。
  # 与 wm.c 一起编进 ming-wm，同时被 tests/test-showing-desktop.c 单测。
  'src/showing-desktop.c',
  # M7：窗口吸附/平铺的纯逻辑（无 xcb 连接）。
  # 缺陷形态：契约把 `window.snap_left/<Super>Left` 与 `snap_right/<Super>Right`
  # 标为**「是」级**（必须实现），但实现前 src/ 里 grep `tile`/`snap` 全空。
  # 对小白来说这是最关键的缺失：「拖到屏幕边缘自动半屏」是现代桌面的基本手势。
  # 与 wm.c 一起编进 ming-wm，同时被 tests/test-snap.c 单测。
  'src/snap.c',
  # M7：窗口循环（Alt+Tab）与工作区切换的纯逻辑（无 xcb 连接）。
  # 缺陷形态：契约 `:490`/`:491`/`:498` 把 window.cycle、window.cycle_reverse、
  # workspace.switch.1..9 标为**「是」级**，但实现前全仓 `MING_KEYSYM_TAB` 0 处、
  # `switch_workspace` 0 处 —— **而顶栏一直在显示「工作区 1」**（panel.py 硬编码）。
  # 对小白来说这是最基础的缺失：开两个窗口就得用鼠标点，没法切工作区。
  # 与 wm.c 一起编进 ming-wm，同时被 tests/test-cycle.c 单测。
  'src/cycle.c',
  # 裸 <Super> 轻点手势的纯逻辑（契约 `:467` launcher.toggle）。
  'src/superkey.c',
  'src/cm_selection.c',
  'src/wm-settings-state.c',
)

ming_wm_deps = [xcb_dep, xcb_randr_dep, freetype_dep, fontconfig_dep]
foreach d : [xcb_render_dep, xcb_composite_dep, xcb_damage_dep, xcb_res_dep]
  if d.found()
    ming_wm_deps += d
  endif
endforeach

ming_wm = executable(
  'ming-wm',
  ming_wm_sources,
  include_directories: ming_wm_inc,
  dependencies: ming_wm_deps,
  c_args: wm_flags,
  install: true,
  install_dir: get_option('bindir'),
)

# 单测：cmocka。默认不构建，用 -Dtests=true 打开，避免构建机上缺 libcmocka 时
# 整棵 desktop/ 树都编不过。
if get_option('tests')
  cmocka_dep = dependency('cmocka', version: '>= 1.1')
  subdir('tests')
endif

summary({
  'XRes agent focus': xcb_res_dep.found(),
  'ming-wm version': meson.project_version(),
  'sources built': 'M1: main/wm/composite/geometry/ewmh/input/ping/titlebar-text/monitor (9 files)',
  'titlebar text': 'freetype2 + fontconfig -> XRender glyphs',
  'tests enabled': get_option('tests'),
}, section: 'ming-wm')
