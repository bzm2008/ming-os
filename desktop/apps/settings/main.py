# 职责：设置中心（唯一设置 UI）。面向小白的单一入口：外观、显示、声音、网络、电源、账户、更新、隐私、关于。左栏分类 + 右栏卡片，全部走 Settings1 后端，自身不直接写配置文件（写入者是 ming-settings 后端进程）。
# 契约：docs/design/ming-desktop-dbus-api.md（§3 os.ming.Settings1）
#       docs/design/ming-desktop-config-schema.md（§1 settings.json）
# 状态：skeleton（未实现）
# 负责人：ming-settings（设置中心）
import sys


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    # TODO：Gtk.Application(application_id="os.ming.app.settings") + Adw.ApplicationWindow
    #       + 加载 ~/.cache/ming/tokens.css + 读 Settings1 的对应 section
    raise SystemExit(
        "ming-settings: skeleton，尚未实现（契约见 docs/design/）"
    )


if __name__ == "__main__":
    sys.exit(main())
