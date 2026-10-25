# 职责：dock —— 常驻应用图标、运行中指示点、启动动画、自动隐藏与放大效果；
#       通过 _NET_CLIENT_LIST / _NET_ACTIVE_WINDOW 与 ming-wm 对话，
#       通过 org.freedesktop.Notifications 弹"无法打开此应用"反馈。
# 契约：docs/design/ming-desktop-config-schema.md（§2 shell.json 的 dock.* 键）
#       docs/design/ming-desktop-ewmh-matrix.md（§2.2 _NET_CLIENT_LIST 的消费方约定）
# 状态：skeleton（未实现；替代 assets/ming-taskbar.py 与 plank）
# 负责人：ming-shell（桌面外壳）
