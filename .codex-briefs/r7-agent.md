# Round 7：预览通道加固（REL-004 对齐）+ 活动触发溯源（EXEC-007）

背景：把 Muse 报告的 297 条断言对我们逐类核了一遍，其中两条是**安全/可观测性硬缺口**，本轮补掉。

## 1. 预览通道逐帧校验（安全，最高优先级）

现状（我自己读的）：
- `app-editor/preview-bridge.mjs:12` → `frame.contentWindow.postMessage({type:'ming:init', version:1}, '*', [port2])`
- 宿主端没有任何来源校验：没有 `event.source === frame.contentWindow`、没有 `event.origin` 判断
- `preview-protocol.mjs` 只校验 `version` 和 `id` 长度，**没有握手密钥**

Muse 的做法（REL-004，T 级证据）：宿主↔iframe 建 MessagePort 后，**逐帧校验 `frameSecret`**，
交接失败有显式错误。我们要对齐这条。

要求：
- 每帧新建预览时生成本次会话的随机密钥（`crypto.randomUUID()` 或 `crypto.getRandomValues`，
  不要 Math.random），随 `ming:init` 一起下发
- 子帧后续每条消息必须带该密钥；宿主 `port1.onmessage` 先校验密钥，再校验
  `event.source === frame.contentWindow`，不匹配直接丢弃并计数（现有 20 条上限保留）
- 宿主→帧的回复：如果 iframe 是 `data:`/`sandbox` 导致的 `null` origin，`'*'` 无法避免——
  那就**必须靠密钥 + source 校验兜住**，并在代码注释里写清"为什么这里只能是 `*`"
- 协议版本：密钥是必需字段后，建议 `version` 升到 2，并让 `hostReply` 拒绝 v1 无密钥的消息
- 测试（必须能在 macOS 跑）：不加密钥 → 丢弃；密钥错 → 丢弃；`event.source` 不符 → 丢弃；
  正确密钥 + 正确 source → 正常回 `host.info`

## 2. 活动记录加触发溯源（EXEC-007 对齐）

现状：`lib/tasks.mjs` 里 `runs` 有 `source` 列，但 `activities` 只有
`tool/args/result/executed_at` —— **追不到"谁触发、为什么触发"**。

要求：
- `activities` 增加 `trigger_source`（`manual` / `schedule` / `event` / `resume`）与
  `trigger_reason`（自由文本，可空）
- 迁移要幂等：老库里表已存在时用 `ALTER TABLE` 补列；新装直接建全
- 记录路径：run 创建时把 `source` 下传到每条 activity；重跑（rerun_task）标 `resume` 并写明来源 job_id
- 查询输出：`list_tasks` / `get_task_status` 的返回里要能看到这两列，否则等于没加
- 测试：迁移幂等（同库跑两次）、写入后能读回、rerun 的 trigger 正确

## 纪律

- 只改 `apps/ming-agent/**`、`tests/test_ming_agent_*.py`
- 不许改 `build_onion_os.sh`、`modules/**`、`apps/ming-browser/**`、`system/**`
- 不许开 shell（`--no-builtin-tools` 与 shellPath 保持现状），不许把编造输出的修复回退
- 交付：改动文件路径、每条测试命令+输出、没验证的和原因
