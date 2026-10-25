# 职责：ming-wm 的构建定义（作为 desktop/ 顶层项目的 subdir 被包含）。
#       当前只编译 src/main.c（可编译的最小 xcb 探针），用于在构建机上验证
#       meson/ninja/libxcb 工具链是否通。
# 契约：docs/build/desktop-build.md
# 状态：skeleton（wm.c / composite.c / geometry.c / ewmh.c / input.c 尚未纳入编译）
# 负责人：ming-wm（窗口管理 + 合成，C11 + xcb，单进程）

# 注意：这里不调用 project()。顶层 desktop/meson.build 已经声明了 C11 /
# warning_level=3 / werror=true，子目录只负责列出目标。
# 想单独构建 wm 时用：meson setup build-wm desktop -Dwm-only=true（见 README）。

# 依赖集合（Debian 包见 docs/build/desktop-build.md）：
#   xcb         → libxcb1-dev
#   xcb-render  → libxcb-render0-dev（合成器）
#   xcb-composite/xcb-damage → 合成器窗口捕获（M2 接入）
# 刻意不引入 xcb-icccm：WM_CLASS/WM_HINTS 直接读属性，保持最小依赖。
xcb_dep = dependency('xcb', version: '>= 1.13')
xcb_render_dep = dependency('xcb-render', version: '>= 1.13', required: false)
xcb_composite_dep = dependency('xcb-composite', version: '>= 1.13', required: false)
xcb_damage_dep = dependency('xcb-damage', version: '>= 1.13', required: false)

# include/ 下的公共头给 wm 自己和其他组件（session 需要读 _NET_*）共用。
ming_wm_inc = include_directories('include')

# M1 垂直切片：全部 6 个源文件纳入编译。
ming_wm_sources = files(
  'src/main.c',
  'src/wm.c',
  'src/composite.c',
  'src/geometry.c',
  'src/ewmh.c',
  'src/input.c',
  'src/ping.c',
)

ming_wm_deps = [xcb_dep]
foreach d : [xcb_render_dep, xcb_composite_dep, xcb_damage_dep]
  if d.found()
    ming_wm_deps += d
  endif
endforeach

ming_wm = executable(
  'ming-wm',
  ming_wm_sources,
  include_directories: ming_wm_inc,
  dependencies: ming_wm_deps,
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
  'ming-wm version': meson.project_version(),
  'sources built': 'M1: main/wm/composite/geometry/ewmh/input (6 files)',
  'tests enabled': get_option('tests'),
}, section: 'ming-wm')
