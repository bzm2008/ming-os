# Round 3：Electron 确定性 + 报告校准（Lead 派单，短任务）

## 我替你补的环境（这些现在都是真的，你可以直接用）

codex 沙箱挡了 npm 网络（`connect EPERM 127.0.0.1:7897`），所以我（Lead）在宿主上补装了依赖。
**这不是替你写代码，是环境准备**：

- `apps/ming-agent`：`npm install` 完成，`@earendil-works/pi-coding-agent` **1.6.0** 已装
- 实测 `./bin/pi --version` → `1.6.0`
- 实测 `./bin/pi --check` → `Ming extension OK (create_app, edit_app, get_task_status, list_tasks, preview_app, read, rerun_task); shell disabled.`
- `apps/ming-agent/app-editor`：`npm install` + `npm run build` 完成，`dist/` 里有 `editor-ui.js`(8.2MB)、`editor.worker.js`、`editor-ui.css`、codicon 字体
- `websockets` 15.0.1 已装进 `/tmp/ming-verify-venv`

**我跑的测试（用我自己的 venv，不是听你说）**：

```
/tmp/ming-verify-venv/bin/python -m pytest tests/test_ming_ai_dbus.py tests/test_ming_sentinel_dbus.py \
  tests/test_ming_browser.py tests/test_ming_agent_pi_tasks.py tests/test_ming_agent_pi_permissions.py \
  tests/test_ming_agent_pi_mobile.py tests/test_ming_agent_pi_apps.py tests/test_ming_agent_pi_config.py \
  tests/test_ming_agent_pi_install.py tests/test_ming_agent_cli.py -q
→ 41 passed in 2.48s
```

也就是说你上一轮报的「1 失败 1 跳过」**已经不是当前状态**了：Pi 安装测试绿、WebSocket 测试绿、编辑器测试绿，零 skip。

**build_onion_os.sh 的补丁我已经合并**（agent 补丁 + browser 的 `lead-image-gate.patch`），
`bash -n build_onion_os.sh` 通过，gate 的 Python 块 `py_compile` 通过。**你不用再给补丁、也别再改这个文件。**

## 本轮只有 3 件事

### 1. Electron 二进制的确定性（真缺口，会卡死镜像构建）

事实：本机 `apps/ming-agent/app-editor/node_modules/electron/dist/` **不存在**（`npm install` 的
postinstall 被新版 npm 的 allowScripts 策略挡了，`node_modules/electron/path.txt` 也没有）。
而你的镜像 gate 要求 `agent_dir/app-editor/node_modules/electron/dist/electron` 存在 →
**在构建机上只要下载失败或 postinstall 被跳过，构建直接 fail**。

要求：
- `bin/install-system.sh` 里显式保证 electron 二进制就位：装完依赖后检查 `dist/electron`，
  缺失就主动执行 `node node_modules/electron/install.js`；仍失败则**用明确的中文错误信息中止构建**
  （不要留到 gate 阶段才发现）
- 支持镜像源覆盖（腾讯云构建机在中国大陆，GitHub 直连会超时）：
  `ELECTRON_MIRROR=https://npmmirror.com/mirrors/electron/`、`npm_config_registry` 允许外部覆盖，写进 README
- 允许「预置离线缓存」路径（`ELECTRON_CACHE`），并在 README 说明构建机需要什么
- 不要因为这条就让 gate 变松——gate 该要求 electron 就继续要求

### 2. 校准交付报告（不要把过期结论留在仓库里）

更新 `apps/ming-agent/ROUND-2-REPORT.md`（或新写 ROUND-3 报告）：
- 把「Pi 安装失败 / 编辑器 skip」改成当前真实状态，并注明「依赖由 Lead 在宿主补装」
- 加一节「Lead 验收证据」：pi --version、pi --check 输出、41 passed
- 把「旧源码 2027-02-21 删除」改成「**首次 ISO 真机验收通过后删除**」（不写死日历日期）

### 3. 自检，别再改别人的文件

跑一遍你能跑的自检（`bash -n`、`node --check`、`sh -n`、`pytest tests/test_ming_agent_*.py`），
把它们记进报告。**不要改** `build_onion_os.sh`、`modules/02_apps.sh`、`modules/09_ai_services.sh`、
`apps/ming-browser/**`、`system/**`。

## 交付报告格式（缺一项不算交付）

- 改动文件完整路径
- 每条命令 + 关键输出
- 没验证的和原因
- 需要用户拍板的决策
