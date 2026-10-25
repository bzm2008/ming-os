# 职责：ming-shell 包入口 —— 单实例单进程的桌面外壳（顶栏 + dock + 桌面图标 +
#       OSD + 通知）。本文件只暴露包版本与对外符号，不放业务逻辑。
# 契约：docs/design/ming-desktop-ipc-summary.md（§1 组件边界）
#       docs/design/ming-desktop-dbus-api.md（§1 os.ming.Shell1）
# 状态：skeleton（未实现）
# 负责人：ming-shell（桌面外壳）

__version__ = "0.1.0-skeleton"

# 刻意不在这里 import app/panel/dock 等子模块：
# 骨架阶段任何子模块导入都会连锁拉起 GTK，破坏"没有显示也能 import"的可测性。
