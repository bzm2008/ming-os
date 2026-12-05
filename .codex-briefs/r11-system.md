# Round 11：流式可靠性（seq / 统计 / 错误分类）

背景：Round 9 已落地 `Stream` + 三个信号，但缺三样东西，客户端没法做幂等和分流提示。

## 1. 增量带序号

- `StreamDelta(stream_id: s, seq: u, delta: s)` —— **每个流从 1 开始单调递增**，不跳号不重复
- `StreamDone(stream_id: s, delta_count: u, char_count: u)` —— 结束统计
- 断开/取消时已发出的 seq 必须连续；新流从 1 重新开始
- 保持向后兼容：`Chat` 行为不变；`Stream` 的参数形状不变

## 2. 错误分类

`StreamError(stream_id: s, code: s, message: s)`，`code` 只能是这几种：
`offline` / `timeout` / `auth` / `quota` / `server` / `bad_request`

映射规则（写进 README）：
- 无网络 / DNS 失败 / 连接被拒 → `offline`
- 读超时、响应过慢 → `timeout`
- 401/403 → `auth`；429 或配额耗尽 → `quota`
- 5xx / SSE 解析失败 → `server`；prompt 为空等 → `bad_request`

`Chat` 失败保持抛异常不变，但错误消息**前缀** `code:<枚举>: ` 便于调用方分流（README 写清）。

## 3. 验收

```
/tmp/ming-verify-venv/bin/python -m pytest tests/test_ming_ai_dbus.py tests/test_ming_sentinel_dbus.py -q
```
至少新增：seq 从 1 连续递增、done 统计与实际增量吻合、六种错误码各有一条映射测试、
并发两条流各自独立计数、`Chat` 回归不变。

## 纪律
- 只改 `system/**`、两个测试文件、`system/README.md`
- 不许改 `build_onion_os.sh`、`modules/**`、`apps/**`
- 4GB 底线不变；不许新增常驻线程池以外的进程
- 交付：文件路径、命令+输出、没验证的和原因
