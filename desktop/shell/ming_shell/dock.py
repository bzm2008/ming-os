# 职责：dock —— 常驻应用图标、运行中指示点、启动动画、自动隐藏与放大效果；
#       通过 _NET_CLIENT_LIST / _NET_ACTIVE_WINDOW 与 ming-wm 对话，
#       通过 org.freedesktop.Notifications 弹"无法打开此应用"反馈。
# 契约：docs/design/ming-desktop-config-schema.md（§2 shell.json 的 dock.* 键）
#       docs/design/ming-desktop-ewmh-matrix.md（§2.2 _NET_CLIENT_LIST 的消费方约定）
# 状态：skeleton（M3 第 2 步实现；替代 assets/ming-taskbar.py 与 plank）
# 负责人：ming-shell（桌面外壳）
#
# --- M3 第 2 步的接口位置（现在留空，不建窗口）---
#
# class Dock:
#     def __init__(self, application, tokens): ...
#     def present(self): ...
#         # 1) 独立 Gtk.Window，add_css_class("ming-dock")
#         # 2) 贴屏幕**底部**：_NET_MOVERESIZE_WINDOW 发 (0, 屏高-高度)
#         #    （复用 ming_shell/x11.py:send_moveresize）
#         # 3) 必须设 _NET_WM_WINDOW_TYPE_DOCK + _NET_WM_STRUT_PARTIAL，
#         #    否则最大化窗口会被 dock 盖住。⚠ 当前 ming-wm 的
#         #    wintype_is_unmanaged() 把 DOCK 当 unmanaged（不加框、不 reparent），
#         #    但 **workarea 没有按 strut 收缩**（geometry_workarea 传的是
#         #    struts=NULL，见 wm.c:1037/1818）→ 这是 WM 侧的待补项，
#         #    dock 落地时需与 wm 一起验证，不要在 shell 里用假 padding 绕过。
#     def _app_entries(self): ...   # 读 .desktop（XDG data dirs）
#
# 与 app_gtk.py 的接点：ShellApplication.do_activate() 里在 TopBar 之后
# 追加 self._dock = Dock(self, self._tokens); self._dock.present()

