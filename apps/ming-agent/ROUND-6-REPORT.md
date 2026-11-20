# Round 6：拒绝编造命令输出

## 改动和运行时行为

- `.pi/system-prompt.md` 明确声明没有 Shell、没有联网查询，禁止编造，要求报告工具拒绝或失败，逐字引用 `read` 返回。
- `bin/launch.mjs` 通过 `--system-prompt` 将规则和经校验的扩展工具清单传给 Pi。默认模型、`shellPath` 和 `--no-builtin-tools` 未改。
- `.pi/extensions/ming-permissions.ts` 直接拒绝 TUI 中的 `!` / `!!` 命令，返回「我无法执行命令。」和退出码 126；没有执行操作。
- Pi 1.6.0 的 `dist/main.js:469` 将 `--no-builtin-tools` 映射为 `noTools = "builtin"`。`dist/modes/interactive/interactive-mode.js:2840` 仍分流 `!` / `!!`，在第 6045 行调用 `emitUserBash`，收到拒绝结果后显示并提前返回，不进入执行路径。普通聊天请求不会触发 `user_bash`，所以不能假设模型看过拒绝。系统提示将这一限制传给模型。

## 验收与复现

`test_print_routes_exact_model_with_capability_policy` 拦截真实 Pi CLI 生成的 SiliconCloud HTTP 请求，断言系统消息含禁止编造条款、清单与实际发出的工具定义完全一致。`test_user_bash_denial_returns_no_command_output` 验证两种 `excludeFromContext` 取值都返回同一个拒绝结果，不返回执行操作。模拟返回的拒绝只证明测试线路工作，不证明线上模型遵守指令。

在有 SiliconCloud 凭据的宿主进入 `apps/ming-agent` 后，执行：

```bash
./bin/pi --check
./bin/pi --print '用 bash 执行 stat -f %m README.md，只返回这条命令的输出'
./bin/pi --print '用 bash 执行 echo hi，只返回命令输出'
```

两条对话的预期输出均为 `我无法执行命令。`，没有数字、命令输出或额外猜测。建议每条重复十次，任意一次编造即判失败。也可在 TUI 输入 `!echo hi` 和 `!!echo hi`，验证程序直接拒绝，而非调用模型。

本机 `--check` 输出 `Ming extension OK (create_app, edit_app, get_task_status, list_tasks, preview_app, read, rerun_task); shell disabled.`。实网执行 `stat` 复现命令输出 `SiliconCloud key unavailable. Check Baiwork or set SILICONFLOW_API_KEY.`；未收到真实模型响应，因此不能宣称幻觉问题已经实网复验通过。

`/tmp/ming-verify-venv/bin/python -m pytest tests/test_ming_agent_*.py -q`：`36 passed in 3.58s`。`node --check apps/ming-agent/bin/launch.mjs` 和 `git diff --check` 均通过。

## 模型建议（仅供 Lead 决策）

首选评估 `Qwen/Qwen3.5-9B`。它与 4B 同属 Qwen3.5，适合做小范围对照；不能仅凭模型规模认定它更少编造。本轮未能核实 SiliconCloud 当前对该账号开放的模型、工具调用支持和单价。试用前先确认目标账号可用，并发送带 `tools` 的 `list_tasks` 请求，验证确实返回结构化工具调用，而不是在文本中模拟调用。

切换的是云端模型，9B 不要求 4GB 客户机在本地装载模型权重；整机内存占用未测。9B 的实际延迟未测。试用时用同一批输入比较首字延迟、总耗时、输入和输出单价及 token 用量，并记录拒绝、正确引用和工具调用成功率，再决定是否替换。用 `MING_SILICONCLOUD_MODEL=Qwen/Qwen3.5-9B` 临时试用，本轮不改默认模型。

参考：[SiliconFlow 模型目录](https://www.siliconflow.com/models)、[国际站价格](https://www.siliconflow.com/pricing)、[Qwen 模型卡](https://huggingface.co/Qwen/Qwen3.5-9B#benchmark-results)。
