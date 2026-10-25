# 职责：桌面层 —— 壁纸、桌面图标网格、框选、右键菜单、桌面上的新建/重命名/
#       拖放。用 _NET_WM_WINDOW_TYPE_DESKTOP 的窗口承载，不接管 root 属性。
# 契约：docs/design/ming-desktop-ewmh-matrix.md（§4 窗口类型 DESKTOP 的语义）
#       docs/design/ming-desktop-config-schema.md（§2 shell.json 的 desktop.* 键）
# 状态：skeleton（未实现；替代 assets/ming-phone-desktop.py 的桌面层）
# 负责人：ming-shell（桌面外壳）
