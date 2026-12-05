# 职责：Ming 品牌图标与 squircle 应用图标的源文件（SVG）。替代
#       modules/03_desktop.sh 里 generate_ming_icons / generate_squircle_icons
#       两段共 480 行 heredoc 内联 SVG。
# 契约：docs/design/ming-desktop-config-schema.md（§5 令牌中的 icon.* 尺寸键）
# 状态：skeleton（SVG 尚未迁入；当前仍在 modules/03_desktop.sh:1416–1899）
# 负责人：desktop 平台组（视觉）

## 计划布局

```
icons/
├── app/            # 应用图标（ming-settings / ming-files / ming-store / ...）
│   ├── ming-settings.svg
│   ├── ming-files.svg
│   ├── ming-store.svg
│   ├── ming-terminal.svg
│   └── ming-launcher.svg
├── symbolic/       # 顶栏托盘用的单色 symbolic 图标（16/24px）
└── squircle/       # squircle 遮罩模板（第三方图标套用，替代 generate_squircle_icons）
```

## 迁移规则

1. 从 `modules/03_desktop.sh:1418-1828`（generate_ming_icons）与
   `:1829-1899`（generate_squircle_icons）逐条搬出 SVG 源文件，**不再用 heredoc**。
2. 安装路径不变：`/usr/share/icons/hicolor/{32x32,48x48,128x128}/apps/`。
3. 迁移完成的判定：`grep -c 'MENUICON\|LOGOICON\|STOREICON' modules/03_desktop.sh` 为 0，
   且 R4 门禁里对 `ming-settings.svg` 等文件的存在性断言仍然通过。
