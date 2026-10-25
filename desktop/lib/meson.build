# 职责：GTK4 共享库（libming-ui）—— 替代 assets/ming-shell-common.py 与
#       assets/ming-ui-tokens.py。提供：令牌加载（tokens.css/json）、
#       DesktopEntry 解析、窗口/工作区辅助、统一控件样式与动画时长常量。
#       所有 GTK4 组件（shell / 五个标准工具 / greeter）共用，禁止各自复制。
# 契约：docs/design/ming-desktop-config-schema.md（§5 设计令牌 ming-ui-tokens）
# 状态：skeleton（尚未纳入 desktop/meson.build 的 subdir 列表，不参与构建）
# 负责人：desktop 平台组（共享库）

libming_ui_sources = files(
  'ming-ui-tokens.c',
  'ming-desktop-entry.c',
)

# dependency：gtk4 / libadwaita / gio-unix
# shared_library('ming-ui', libming_ui_sources, ...)
