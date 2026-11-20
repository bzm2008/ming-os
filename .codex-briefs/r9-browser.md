# Round 9：侧边栏吃上真流式（CHAT-002 对齐，契约已冻结）

## 0. 契约（Lead 冻结，system 会话正在按同一份实现，别自创形状）

`os.ming.AI1` 新增：

```
方法 Stream(prompt: s, options: a{sv}) -> stream_id: s
信号 StreamDelta(stream_id: s, delta: s)
     StreamDone(stream_id: s)
     StreamError(stream_id: s, message: s)
```

你这一轮的任务是**消费端**：native host 调 `Stream`、订阅三个信号，把增量推给扩展，
侧边栏边收边显示。

## 1. native host 改造（`native-host/ming-browser-host`）

- 先订阅 `StreamDelta/StreamDone/StreamError`，再调 `Stream`（避免丢首块）
- 把增量写成**按行 JSON** 到 stdout（给扩展读），至少三种：
  ```
  {"type":"delta","text":"…"}
  {"type":"done"}
  {"type":"error","message":"断网了，检查一下再试"}
  ```
- 超时与中断：客户端取消（扩展关闭侧边栏/点取消）时，host 要停止转发并退出，
  不留僵尸进程；总超时给个上限（建议 120s）
- **降级**：如果 `Stream` 不存在（旧服务/方法未知），自动回退 `Chat` 一次性返回，
  并且让扩展知道这是"非流式"（多一行 `{"type":"fallback"}` 或 done 里带标记，你自己定，写进 README）

## 2. 扩展侧边栏（`extension/sidebar/`、`background.js`）

- 侧边栏把 `delta` **逐步追加**到答案区（不要每块重建整个 DOM 导致闪烁/光标跳）
- 阶段文案与 Round 7 的三态保持一致：读取页面 → 正在思考 → **流式输出中** → 完成
- 收到 `error` 走 Round 7 的人话错误映射；收到 `fallback` 就把状态退回"一次性返回"
- 取消/Esc 仍要工作：取消后立即回空闲态，忽略迟到增量
- 不许把增量内容拼进日志外发；不许收集 URL；正文 ≥18px、按钮 ≥44px 不回退

## 3. 验收（机器可跑）

- `pytest tests/test_ming_browser.py -q` 全绿，并且**新增**至少三条：
  1. host 的输出行序：`delta`×N → `done`；异常路径 `delta`×N → `error`
  2. 扩展处理：收到 N 个 delta 后文本是拼接结果；`done` 后状态为完成
  3. 降级：`Stream` 不可用时会回退 `Chat` 且扩展进入 fallback 状态
- `./apps/ming-browser/build-xpi.sh` 成功，manifest ID 仍 `ming-browser@ming-os`
- `DESTDIR=<tmp> ./apps/ming-browser/install.sh --image` + `verify-image.py` 仍通过
- `node --check` 所有改动 JS；`python -m py_compile` host

## 纪律

- 只改 `apps/ming-browser/**`、`tests/test_ming_browser.py`、`tests/ming_browser_extension.cjs`
- 不许改 `build_onion_os.sh`、`modules/**`、`apps/ming-agent/**`、`system/**`
- 不许硬编码 key、不许自建代理、不许收集浏览历史
- 交付：改动文件路径、命令+输出、没验证的和原因（Firefox 真机仍需 Debian）
