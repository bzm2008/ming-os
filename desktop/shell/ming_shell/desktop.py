# 职责：桌面层 —— 壁纸、桌面图标网格、框选、右键菜单、桌面上的新建/重命名/
#       拖放。用 _NET_WM_WINDOW_TYPE_DESKTOP 的窗口承载，不接管 root 属性。
# 契约：docs/design/ming-desktop-ewmh-matrix.md（§4 窗口类型 DESKTOP 的语义）
#       docs/design/ming-desktop-config-schema.md（§2 shell.json 的 desktop.* 键）
# 状态：skeleton（M3 第 4 步实现；替代 assets/ming-phone-desktop.py 的桌面层）
# 负责人：ming-shell（桌面外壳）
#
# --- M3 第 4 步的接口位置（现在留空，不建窗口）---
#
# class DesktopLayer:
#     def __init__(self, application, tokens): ...
#     def present(self): ...
#         # 1) 独立 Gtk.Window，**必须** _NET_WM_WINDOW_TYPE_DESKTOP
#         #    （ming-wm 的 wintype_is_unmanaged 会跳过它 → 不加框、不 reparent）
#         # 2) 尺寸 = 整个屏幕，位置 (0,0)，栈序在最底
#         # 3) 右键菜单：Gtk.PopoverMenu，_NET_WM_WINDOW_TYPE_POPUP_MENU
#         #    （harness.py 的 MENU_WINDOW_TYPES 接受 POPUP_MENU/DROPDOWN_MENU/MENU）
#         # 4) 图标网格 + 框选 + 拖放
#     def show_context_menu(self, x, y): ...
#
# 注意：**不写 root 上的 _NET_* 属性**（那是 ming-wm 的独占职责，
# 见 docs/design/ming-desktop-ewmh-matrix.md §1）。

