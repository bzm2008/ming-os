# 职责：ming-shell（GTK4 + libadwaita）的构建定义。单实例单进程，一个进程里
#       同时画顶栏、dock、桌面图标、OSD、通知；提供 os.ming.Shell1、
#       org.freedesktop.Notifications、org.freedesktop.ScreenSaver。
# 契约：docs/design/ming-desktop-dbus-api.md（§1 Shell1、§6 Notifications、§7 锁屏）
#       docs/design/ming-desktop-config-schema.md（§2 shell.json、§5 令牌）
# 状态：skeleton（尚未纳入 desktop/meson.build 的 subdir 列表，不参与构建）
# 负责人：ming-shell（桌面外壳）

# 说明：shell 的语言在契约里没有钉死。当前骨架按 Python + PyGObject 组织
# （ming_shell/*.py），因为 GTK4 的 Python 绑定在目标系统上已由
# gir1.2-gtk-4.0 / gir1.2-adw-1 提供，且现有 assets/ming-*.py 全是 Python，
# 迁移成本最低。若后续决定改 C11 + GTK4，本 meson.build 改为
# gnome = import('gnome') 的 C 目标即可，目录结构不变。

# 打包方式（Python 方案）：
#   install_subdir('ming_shell', install_dir: py3.get_install_dir() / 'ming_shell')
# 入口脚本 desktop/shell/ming-shell 只做 from ming_shell.app import main; main()

py3 = import('python').find_installation('python3')
