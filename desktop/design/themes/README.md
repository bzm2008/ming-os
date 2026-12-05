# 职责：Ming-Dark / Ming-Light 两套主题的 CSS 源文件目录。替代
#       modules/03_desktop.sh 的 install_themes（2144–2705，562 行）与
#       configure_ming_mint_theme（1933–2058）。
# 契约：docs/design/ming-desktop-config-schema.md（§5 设计令牌）
# 状态：skeleton（CSS 尚未迁入；当前仍在 modules/03_desktop.sh）
# 负责人：desktop 平台组（视觉）

## 每套主题的目录约定

```
themes/Ming-Dark/
├── gtk-4.0/gtk.css        # GTK4 主题（新桌面唯一真正需要的）
├── gtk-3.0/gtk.css        # GTK3 兼容（第三方老应用，如 WPS/Electron 老版本）
└── index.theme            # 主题元数据（GtkTheme=Ming-Dark）
```

**明确删除**（旧桌面遗产，新桌面不需要）：
- `xfce-notify-4.0/gtk.css` — Xfce 通知守护的样式，由 ming-shell 的通知自绘取代
- `xfwm4/themerc` — xfwm4 窗口装饰，由 ming-wm 自绘装饰取代

> ⚠️ 这三个文件目前是 R4 门禁的硬编码断言对象（`build_onion_os.sh:2884` 等），
> 删除前必须先按 `docs/build/desktop-module-split.md` §5 替换门禁断言。

## 与令牌的关系

主题 CSS **只引用** `--ming-*` 变量，不定义颜色字面量。颜色值来自 tokens.css，
主题文件负责的是控件结构（圆角、内边距、状态样式）。
