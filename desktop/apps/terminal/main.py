# 职责：终端（VTE）。多标签、配色跟随令牌、快捷键、“以管理员身份运行”；面向小白时默认给出可读提示而不是裸 shell 报错。
# 契约：docs/design/ming-desktop-config-schema.md（§2 shell.json 的 terminal.* 键）
# 状态：skeleton（未实现）
# 负责人：ming-terminal（终端）
import sys


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    # TODO：Gtk.Application(application_id="os.ming.app.terminal") + Adw.ApplicationWindow
    #       + 加载 ~/.cache/ming/tokens.css + 读 Settings1 的对应 section
    raise SystemExit(
        "ming-terminal: skeleton，尚未实现（契约见 docs/design/）"
    )


if __name__ == "__main__":
    sys.exit(main())
