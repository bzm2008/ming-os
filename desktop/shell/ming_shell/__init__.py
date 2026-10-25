# 职责：ming-shell 包入口 —— 单实例单进程的桌面外壳（顶栏 + dock + 桌面图标 +
#       OSD + 通知）。本文件只暴露包版本与对外符号，不放业务逻辑。
# 契约：docs/design/ming-desktop-ipc-summary.md（§1 组件边界）
#       docs/design/ming-desktop-dbus-api.md（§1 os.ming.Shell1）
# 状态：M3 第 1 步（顶栏骨架 + 时钟 + 真实就绪 IPC 已实现）
# 负责人：ming-shell（桌面外壳）

__version__ = "0.1.0"

# 刻意**不**在这里 import app/app_gtk/panel/dock 等子模块：app_gtk 与 panel 会在
# 导入时 require GTK，那会破坏"没有显示 / 没有 PyGObject 也能 import 本包"的
# 可测性（desktop/shell/tests 与 macOS 本机都依赖这一点）。
# 纯逻辑模块（ipc / clock / tokens / x11）由调用方按需显式导入。
