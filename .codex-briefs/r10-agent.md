# Round 10：用真 Electron 把预览握手跑通（不再只有模拟）

## 好消息：Electron 二进制我已经装上了

我用 `ELECTRON_MIRROR=https://npmmirror.com/mirrors/electron/` 装成功：
`app-editor/node_modules/electron/path.txt` → `Electron.app/Contents/MacOS/Electron`
（macOS 布局；Linux 构建机仍是 `dist/electron`，**构建门不要动**）。

所以"Electron 真机端到端"这件事现在可以做了。你上一轮报的"未验证：本机缺少 dist 二进制"过时了。

## 任务：加一个离屏自检模式，跑一次真实握手

在 `app-editor/main.mjs` 加一个**自检开关**（示例命名，你可调整）：
`--self-test-preview <app 目录>`：

1. `app.disableHardwareAcceleration()`，`BrowserWindow` 用 `show: false`（或
   `webPreferences: { offscreen: true }`），**不许弹窗、不许抢焦点**
2. 走真实的 `createWindow` 路径（同样的 session/协议/注入 shim），把 `<app 目录>/index.html` 载入预览
3. 在预览 `webContents` 上 `executeJavaScript` 调 `window.mingHost.info()`，
   拿到结果（期望 `{mode:'preview', apiVersion:2}`）
4. 打印一行 JSON：`{"ok":true,"result":{...},"elapsedMs":N}` 或 `{"ok":false,"error":"…"}`，
   然后 `app.exit(0/1)`；**总时长超过 30s 必须自己退出为非 0**
5. 再补一条反例：故意用错误密钥调 `hostReply`（或直接对 `preview` 发一条无密钥消息），
   断言被丢弃、`ok:false`

约束：
- 不许联网（预览 session 已经会被 webRequest 拦；自检也不许外联）
- 不许改动生产行为：不带 `--self-test-preview` 时行为完全不变
- 不许放宽 CSP / sandbox / 注入逻辑
- **不要改 `build_onion_os.sh` 里的 electron 路径门**（那是 Linux 构建机的布局）

## 验收（要在交付里贴真实输出）

```
cd apps/ming-agent/app-editor
./node_modules/.bin/electron . --self-test-preview ../state/apps/<某个应用目录>
# 或你实现的等价命令
```

至少跑两次：一次成功、一次反例。把你的真实 stdout 贴进报告。

同时保持：
- `/tmp/ming-verify-venv/bin/python -m pytest tests/test_ming_agent_*.py -q` 全绿
- `node --check` 所有改动的 JS
- `MING_AGENT_STATE_DIR=$(mktemp -d) ./bin/pi --check` 仍 OK

## 纪律

- 只改 `apps/ming-agent/**`、`tests/test_ming_agent_*.py`
- 不许开 shell、不许回退防编造提示、不许改别人文件
- 交付：文件路径、真实命令与输出（Electron 那两行 JSON 必须是真的跑出来的）、没验证的和原因
