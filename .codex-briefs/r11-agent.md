# Round 11：4GB 底线证据 + 小程序管理

背景：Ming OS 的硬约束是「4GB 内存 + 机械硬盘」。现在有 Pi + Node + Electron 三个运行时，
必须给出真实内存数据与降级策略；另外小程序现在只能创建/编辑/预览，不能列出和删除。

## 1. 4GB 底线：实测 + 降级
- 实测并记录（README 里写具体数字，不要写"很低"这种词）：
  - `pi` 空跑与一次对话的峰值 RSS
  - `app-editor` 启动后的 RSS（能起就起；起不来写清原因）
  - 给出结论：4GB 机器上把 Pi + 浏览器 + 编辑器同时开是否安全
- 启动前检查可用内存（读 `/proc/meminfo` 的 MemAvailable；mac 用 `os.freemem()` 兜底）
  - 低于阈值（建议 600MB）时：拒绝启动 Electron 编辑器，给中文提示「内存不足，先关掉其他程序」
  - 提示必须是人话，不许抛 traceback
- 这段逻辑抽成纯函数（便于测试）：`memory_budget(availableBytes) -> {allowEditor: bool, reason: str}`

## 2. 小程序管理
- 新增 Pi 工具 `list_apps()`：列出已创建的小程序（名称、大小、修改时间）
- 新增 `delete_app(app_id)`：**写操作，必须走 Sentinel 审批**，被拒则不删
- 删除要防路径穿越：只允许删除 apps 目录下、名字符合 slug 规则的目录
- 工具集变化会牵动 `--check` 与 extension 测试里的工具清单断言，**同步更新**（不许放宽断言）

## 3. 验收
```
/tmp/ming-verify-venv/bin/python -m pytest tests/test_ming_agent_*.py -q
MING_AGENT_STATE_DIR=$(mktemp -d) ./bin/pi --check
```
至少新增：内存预算三档（充足/临界/不足）、list_apps 返回结构、delete_app 被拒时不删除、
delete_app 允许时删除且不留残留、slug 校验拒绝 `../`。

## 纪律
- 只改 `apps/ming-agent/**`、`tests/test_ming_agent_*.py`、`apps/ming-agent/README.md`
- 不许开 shell、不许回退防编造提示、不改 build 脚本/modules/其他 apps/system
- 交付：文件路径、命令+输出、实测内存数字、没验证的和原因
