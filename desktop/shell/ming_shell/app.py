# 职责：ming-shell 的应用对象与进程生命周期 —— Gtk.Application（GTK4 + libadwaita）
#       with application_id="os.ming.Shell"（保证单实例）、激活/退出、D-Bus 名字
#       注册（os.ming.Shell1 / org.freedesktop.Notifications / ScreenSaver）、
#       以及把面板/dock/桌面/OSD/通知各层装配到同一个 Gtk.ApplicationWindow 体系里。
# 契约：docs/design/ming-desktop-dbus-api.md（§1 Shell1、§6 Notifications、§7 锁屏）
#       docs/design/ming-desktop-ipc-summary.md（§3 启动顺序：shell 在 wm 之后）
# 状态：skeleton（未实现；main() 只打印说明并返回 1）
# 负责人：ming-shell（桌面外壳）


def main(argv=None):
    """进程入口。真正的实现应：
    1. Adw.init() / Gtk.init()
    2. 加载 ~/.cache/ming/tokens.css（由 ming-tokens-gen 生成）
    3. 读 ~/.config/ming/shell.json（bootstrap 只读一次）
    4. 注册 D-Bus 名字与对象，置 Shell1.Ready = true
    5. app.run(argv)
    """
    raise SystemExit(
        "ming-shell: skeleton，尚未实现（契约见 docs/design/ming-desktop-dbus-api.md）"
    )
