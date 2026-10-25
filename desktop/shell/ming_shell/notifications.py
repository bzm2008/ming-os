# 职责：通知 —— 实现 org.freedesktop.Notifications（Notify/CloseNotification/
#       GetCapabilities/GetServerInformation + 信号），通知中心历史、
#       免打扰、按应用分组与降噪规则（替代 03_desktop.sh 的通知降噪段）。
# 契约：docs/design/ming-desktop-dbus-api.md（§6 org.freedesktop.Notifications）
# 状态：skeleton（M3 第 5 步实现；替代 assets/ming-notifications.py）
# 负责人：ming-shell（桌面外壳）
#
# --- M3 第 5 步的接口位置（现在留空，不注册 D-Bus 名字）---
#
# class NotificationDaemon:
#     def __init__(self, connection, tokens): ...
#     def export(self): ...
#         # 在 Gio.DBusConnection 上注册 org.freedesktop.Notifications
#         # 方法：Notify / CloseNotification / GetCapabilities /
#         #       GetServerInformation（契约 §6）
#         # 信号：NotificationClosed / ActionInvoked
#     def notify(self, app_name, replaces_id, app_icon, summary, body,
#                actions, hints, expire_timeout) -> uint32: ...
#
# ⚠ 与就绪探测的关系：session 的 COMP_NOTIFICATIONS 用 **IPC ping** 判据
# （session-probe.c:ming_probe_kind_for），而 ming_shell/ipc.py 已经为
# "notifications" 建了 socket 并应答 ping —— 所以**第 1 步起该组件就判 ready**。
# 这只表示"ming-shell 进程活着且 IPC 在应答"，**不代表** D-Bus 通知服务已实现；
# 真正的 org.freedesktop.Notifications 是第 5 步的事。
# 复活 28 处 notify-send 依赖第 5 步。

