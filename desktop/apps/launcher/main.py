# 职责：启动器（Spotlight 式）。Super 键唤起的全屏浮层：应用搜索、文件搜索、计算器/单位换算、系统动作（关机/设置项跳转）。
# 契约：docs/design/ming-desktop-dbus-api.md（§1 Shell1 的 ShowLauncher）
# 状态：skeleton（未实现）
# 负责人：ming-launcher（启动器）
import sys


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    # TODO：Gtk.Application(application_id="os.ming.app.launcher") + Adw.ApplicationWindow
    #       + 加载 ~/.cache/ming/tokens.css + 读 Settings1 的对应 section
    raise SystemExit(
        "ming-launcher: skeleton，尚未实现（契约见 docs/design/）"
    )


if __name__ == "__main__":
    sys.exit(main())
