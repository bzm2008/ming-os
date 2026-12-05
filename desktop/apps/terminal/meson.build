# 职责：ming-terminal 的构建定义与安装布局。
# 契约：docs/design/ming-desktop-config-schema.md（§2 shell.json 的 terminal.* 键）
# 状态：skeleton（尚未纳入 desktop/meson.build 的 subdir 列表，不参与构建）
# 负责人：ming-terminal（终端）

# 语言选择：GTK4 + PyGObject（与 shell 一致），目标系统已由
# gir1.2-gtk-4.0 / gir1.2-adw-1 / python3-gi 提供运行时。
# 安装布局（实现后启用）：
#   install_subdir('.', install_dir: py3.get_install_dir() / 'ming_terminal')
#   install_data('ming-terminal', install_dir: get_option('bindir'))
py3 = import('python').find_installation('python3')
