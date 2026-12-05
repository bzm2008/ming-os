# 职责：ming-files 的构建定义与安装布局。
# 契约：docs/design/ming-desktop-dbus-api.md（§3 Settings1 的默认应用键）
#       docs/design/ming-desktop-ipc-summary.md（§2 接口消费矩阵）
# 状态：skeleton（尚未纳入 desktop/meson.build 的 subdir 列表，不参与构建）
# 负责人：ming-files（文件管理器）

# 语言选择：GTK4 + PyGObject（与 shell 一致），目标系统已由
# gir1.2-gtk-4.0 / gir1.2-adw-1 / python3-gi 提供运行时。
# 安装布局（实现后启用）：
#   install_subdir('.', install_dir: py3.get_install_dir() / 'ming_files')
#   install_data('ming-files', install_dir: get_option('bindir'))
py3 = import('python').find_installation('python3')
