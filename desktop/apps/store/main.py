# 职责：应用商店。搜索/分类/详情/安装卸载/更新，来源包含 Debian 仓库、官方签名 catalog、Flatpak 与本地 deb/AppImage；安装动作经 polkit 授权。
# 契约：docs/design/ming-desktop-dbus-api.md（§4 os.ming.Store1）
# 状态：skeleton（未实现）
# 负责人：ming-store（应用商店）
import sys


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    # TODO：Gtk.Application(application_id="os.ming.app.store") + Adw.ApplicationWindow
    #       + 加载 ~/.cache/ming/tokens.css + 读 Settings1 的对应 section
    raise SystemExit(
        "ming-store: skeleton，尚未实现（契约见 docs/design/）"
    )


if __name__ == "__main__":
    sys.exit(main())
