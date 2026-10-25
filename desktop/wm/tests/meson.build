# 职责：ming-wm 的 C 单测（cmocka）。覆盖纯逻辑：geometry.c（矩形/工作区/strut/
#       尺寸约束）、ewmh.c（类型表、状态排序、_NET_SUPPORTED 原子集合）、
#       ping.c（PING 状态机）、composite.c 的纯逻辑（damage 合并/裁剪/
#       壁纸适配/帧预算/settings 键提取）与 titlebar-text.c 的纯逻辑
#       （UTF-8 解码 / Latin-1 转码 / 宽度预算截断）。
#       这些用例**不依赖 X server**，可在任意构建机跑。
# 契约：docs/design/ming-desktop-ewmh-matrix.md §2.1/§3.0/§4.0/§5.1/§5.2/§5.3/§6.2/§7.4/§8.2/§9.4
# 状态：M1（36 条纯逻辑用例 + 标题栏文字纯逻辑）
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
