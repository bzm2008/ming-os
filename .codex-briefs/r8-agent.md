# Round 8：预览握手补上"子帧侧"（v2 协议现在只有宿主一半）

## 我验收 Round 7 时发现的问题

你把宿主侧加固了（逐帧 `frameSecret` + `event.source` + `origin==='null'`，很好），但我全仓 grep 了一遍：

```
$ grep -rln "postMessage" --include='*.js' --include='*.mjs' --include='*.html' apps/ming-agent | grep -v node_modules | grep -v /dist/
./app-editor/preview-bridge.mjs          ← 只有这一个
```

`lib/basic.html`、生成的应用、`app-editor/editor-ui.js` 里**都没有** `ming:init` 的处理方。
后果有两条：
1. `host.info` 这类 RPC **永远回不来**（没有任何真实子帧会带密钥发请求）；
2. 原来的端口路径现在也死了——`port1.onmessage` 收到的消息没有 `event.source`，会被你的新校验直接丢掉。

也就是说：**加固到位了，握手从来没通过**。本轮把它补完整。

## 要做的（就这一件事，做扎实）

### 在服务端注入子帧 shim（不要逐个改应用）

`app-editor/main.mjs` 的 `ming-preview` 协议处理里，`appRoute(version)` 返回的是 `code`（应用 HTML）。
在那个响应里**注入一段内联 shim 脚本**，这样对"新建的应用"和"编辑器里改过的应用"都生效，
不用去改每个应用的 HTML。

`appHeaders` 里 `script-src 'unsafe-inline'` 已经允许内联脚本，注入不需要改 CSP（但你要确认没有别的
指令会挡，比如 `sandbox` 之外的 `default-src 'none'` 对内联脚本的影响）。

shim 的职责：
- 监听 `message`，只接受 `event.source === window.parent` 且
  `data?.type === 'ming:init'`、`data.version === 2`、`data.frameSecret` 为非空字符串的消息
- 记住密钥，提供 `window.mingHost.request(method, params)`：返回 Promise，
  生成 `id`（限长），用 `window.parent.postMessage({type:'ming:request', version:2, frameSecret, id, method, params}, '*')`
  发出；收到 `{type:'ming:response', frameSecret 匹配, id 匹配}` 时 resolve/reject
- 超时（比如 15s）reject，不许挂死；密钥不匹配的回复直接丢弃
- 暴露 `window.mingHost.info()` 作为最小可用方法
- **失败必须安全**：注入或握手失败时，应用本身仍能正常显示（预览不能因此白屏）

### 注入的两个细节

- 注入点要稳：有 `<head>` 就插在 `<head>` 之后，没有就插在文档最前；**幂等**（重复注入不叠加）
- 不许破坏 `<!doctype html>`（必须仍是文档第一行）

## 验收（必须能机器跑，别只写"手测通过"）

1. `injectPreviewShim(html)` 是纯函数（单独文件，例如 `app-editor/preview-client.mjs`）：
   - 有 head / 无 head / 空串 三种输入都正确
   - 幂等：注入两次结果只含一份 shim
   - doctype 保持第一行
2. shim 行为用 `node:vm` 模拟（参考 `tests/ming_browser_extension.cjs` 的做法）：
   - 正确 `ming:init` → 发 `ming:request` 且带同一密钥
   - 错误密钥/非父窗口来源 → 不建立会话、不回包
   - 收到的回复密钥不匹配 → 丢弃；匹配 → Promise resolve
3. shim 源码本身能被 `node --check` 解析（把注入的脚本文本写成临时文件检查）
4. 原有 38 个 agent 测试仍全绿；`./bin/pi --check` 仍 OK；`node --check` 所有改动的 JS/mjs

## 纪律

- 只改 `apps/ming-agent/**`、`tests/test_ming_agent_*.py`、`tests/` 下新增的 JS 测试
- 不许改 `build_onion_os.sh`、`modules/**`、`apps/ming-browser/**`、`system/**`
- 不许开 shell、不许回退防编造提示
- 交付：改动文件路径、每条命令+输出、没验证的和原因（Electron 二进制缺失时端到端确实跑不了，要写明）
