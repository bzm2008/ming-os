# 职责：GTK4 共享库（libming-ui）—— 替代 assets/ming-shell-common.py 与
#       assets/ming-ui-tokens.py。提供：令牌加载（tokens.css/json）、
#       DesktopEntry 解析、窗口/工作区辅助、统一控件样式与动画时长常量。
#       所有 GTK4 组件（shell / 五个标准工具 / greeter）共用，禁止各自复制。
#       **另外**：本目录同时是 `ming-tokens-gen`（令牌生成器）与其 Python 包
#       `ming_tokens/` 的家 —— 那一部分已经在安装，见下面的 install 规则。
# 契约：docs/design/ming-desktop-config-schema.md（§5 设计令牌 ming-ui-tokens）
# 状态：**部分落地** ——
#         ming-tokens-gen + ming_tokens/：已安装（本节最后两段）
#         libming-ui 共享库（ming-ui-tokens.c / ming-desktop-entry.c）：仍是 skeleton，
#         未纳入 desktop/meson.build 的 subdir 列表，不参与构建（M6 的活）
# 负责人：desktop 平台组（共享库）

libming_ui_sources = files(
  'ming-ui-tokens.c',
  'ming-desktop-entry.c',
)

# dependency：gtk4 / libadwaita / gio-unix
# shared_library('ming-ui', libming_ui_sources, ...)

# --- 令牌生成器（在安装）-----------------------------------------------------
#
# 为什么要单独一段：`ming-tokens-gen` 是一切视觉的源头 —— 用户在
# 「设置 → 关怀模式」里改 `care.icon_scale` 之后，只有它重新生成
# tokens.css，顶栏 / Dock / 各应用才会真的变样。
#
# **它之前从来没被安装过**（本文件是 skeleton，零 install 语句），
# 于是 `ming-settings` 的 `regenerate_tokens()` 在装好的系统上两头都找不到
# → 关怀模式的倍率改了也不生效，而界面上还显示"已应用"。
#
# 落位与 desktop/shell、desktop/terminal 同一套（两者必须同 prefix，否则
# ming-tokens-gen 的 sys.path 探测找不到包）：
#   <prefix>/bin/ming-tokens-gen            ← 可执行
#   <prefix>/lib/ming-os/ming_tokens/       ← Python 包
#
# ming-tokens-gen 里的探测逻辑（`_here` → `<prefix>/lib/ming-os`）与本布局配套，
# 改这个 install_dir 时必须同步改那边。
py3_lib = import('python').find_installation('python3', required: true)

ming_tokens_libdir = get_option('prefix') / get_option('libdir') / 'ming-os'

# install_mode 必须可执行 —— ming-settings 直接按路径 exec 它。
install_data(
  'ming-tokens-gen',
  install_dir: get_option('bindir'),
  install_mode: 'rwxr-xr-x',
)

# 整包安装（与 shell / terminal 共用 <prefix>/lib/ming-os，import 名不冲突）。
install_subdir(
  'ming_tokens',
  install_dir: ming_tokens_libdir,
)

message(
  'ming-tokens-gen → ' + (get_option('bindir') / 'ming-tokens-gen') +
  ' ; 包 → ' + (ming_tokens_libdir / 'ming_tokens')
)
