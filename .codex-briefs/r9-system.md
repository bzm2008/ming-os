# Round 9：AI 流式接口（新增冻结契约）+ 审批"稍后再说"（PERM-004）

## 0. 契约已由 Lead 冻结，照这个实现，不要自行改形状

`os.ming.AI1` 新增（其余方法不变）：

```
方法 Stream(prompt: s, options: a{sv}) -> stream_id: s
信号 StreamDelta(stream_id: s, delta: s)
     StreamDone(stream_id: s)
     StreamError(stream_id: s, message: s)
```

约束（写进 README 与代码注释）：
- `Stream` 立即返回 `stream_id`（UUID 或随机 hex），真正的内容经信号推送；
  调用方先订阅信号、再调方法，避免丢首块（README 要写这句）
- 并发上限 4 条流；超出直接返回 `StreamError` 语义（方法抛 D-Bus 错误或立即发 StreamError）
- 每条流结束必发且只发一次 `StreamDone` 或 `StreamError`
- 沿用现有 `_api_key()` 解析链，允许 env / secrets.env / config；key 缺失时**先 StreamError 再返回**
- 网络失败、HTTP 非 200、SSE 解析失败都要映射成 `StreamError(message=人话)`，不许静默
- 4GB 底线不变：流式要用 `urllib` 逐块读（`readline`），不许整包缓冲，不许新增常驻进程；
  空闲 5 分钟退出逻辑对"有活跃流"要豁免
- 不实现 `Stream` 也不许影响 `Chat` 的现有行为（回归必须覆盖）

## 1. PERM-004：审批"稍后再说"（snooze）

现状：审批是"批准/拒绝/改后放行"三选一，没有"稍后再问"。

要求：
- `RequestPermission` 的 details 里可选 `snooze_seconds`（默认无）；
  用户在对话框点「稍后再问」时，返回 `(approved=False, modified_args={"snoozed_until": <epoch>})`
- 存一张 `snoozed` 表（operation、args_digest、snoozed_until、created_at），
  同时写一条 audit（decision=`snooze`）
- 提供查询/撤销：`ming-sentinel --snoozed` 列出、`--unsnooze <id>` 删除
- **不许**后台常驻轮询；到期后由下一次同样的 `RequestPermission` 重新询问（读表判断即可）
- 测试：snooze 返回结构、表写入与撤销、audit 记录、以及"到期后再次请求会重新弹窗"的判断逻辑（纯函数）

## 纪律

- 只改 `system/**`、`tests/test_ming_ai_dbus.py`、`tests/test_ming_sentinel_dbus.py`、`system/README.md`
- 不许改 `build_onion_os.sh`（如果你认为必须加构建门，把补丁写成待合并块放报告里）、`modules/**`、`apps/**`
- GTK 对话框在 macOS 验不了，测试只覆盖数据层与信号契约（用 dbus 的假 bus 或直接调内部函数）
- 交付：改动文件路径、命令+输出、没验证的和原因
