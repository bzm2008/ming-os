# 职责：设计令牌的**源文件说明**。真正的令牌数值以 docs/design/
#       ming-desktop-config-schema.md §5 为唯一权威；本目录只放生成器的输入与
#       产物约定，不复制数值（复制必然漂移）。
# 契约：docs/design/ming-desktop-config-schema.md（§5 设计令牌 ming-ui-tokens）
# 状态：skeleton（生成器与产物尚未实现）
# 负责人：desktop 平台组（视觉）+ ming-shell（消费方）

## 约定

| 项 | 约定 |
|---|---|
| 权威来源 | `docs/design/ming-desktop-config-schema.md` §5.2–§5.x 的表格 |
| 生成器 | `ming-tokens-gen`（随 ming-shell 启动或设置变化时运行） |
| 输入 | `~/.config/ming/settings.json` + 关怀模式开关 |
| 产物 1 | `~/.cache/ming/tokens.css`（GTK4 CSS，`:root` 下的 `--ming-*` 变量） |
| 产物 2 | `~/.cache/ming/tokens.json`（机器可读，供非 GTK 组件、greeter、HTML 预览） |
| 命名 | `--ming-<category>-<name>`，见契约 §7 命名与端口约定 |
| 变更生效 | `GFileMonitor` 监听 → 重载 CSS，≤200ms，无需重启应用 |

## 本目录未来的文件

- `tokens/tokens.schema.json` — 令牌名与类型的机读 schema（生成器与消费方的契约）
- `tokens/generate.py` — 生成器实现（产出 tokens.css / tokens.json）
- `tokens/preview.html` — 令牌预览页（设计师用，读取 tokens.json）

## 明确不做的事

- 不在本目录硬编码颜色值。任何"这里改一下颜色"都必须改契约表格，否则
  shell / 工具 / greeter 三处会漂移。
