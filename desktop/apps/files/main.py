# 职责：文件管理器。列表/网格双视图、路径面包屑、搜索、复制/移动/删除、外接设备挂载与弹出、与 ming-store 的“用某应用打开”联动。
# 契约：docs/design/ming-desktop-dbus-api.md（§3 Settings1 的默认应用键）
#       docs/design/ming-desktop-ipc-summary.md（§2 接口消费矩阵）
# 状态：skeleton（未实现）
# 负责人：ming-files（文件管理器）
import sys


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    # TODO：Gtk.Application(application_id="os.ming.app.files") + Adw.ApplicationWindow
    #       + 加载 ~/.cache/ming/tokens.css + 读 Settings1 的对应 section
    raise SystemExit(
        "ming-files: skeleton，尚未实现（契约见 docs/design/）"
    )


if __name__ == "__main__":
    sys.exit(main())
