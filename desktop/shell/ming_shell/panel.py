# 职责：顶栏 —— 左侧 Ming 菜单/应用名、中间工作区与窗口标题、右侧托盘区
#       （状态指示、音量/亮度、时钟、系统菜单）。承载全局菜单与状态图标。
#       不写 root 上的 _NET_* 属性（那是 ming-wm 的独占职责）。
# 契约：docs/design/ming-desktop-config-schema.md（§2 shell.json 的 panel.* 键）
#       docs/design/ming-desktop-ewmh-matrix.md（§1 边界）
# 状态：skeleton（未实现）
# 负责人：ming-shell（桌面外壳）
