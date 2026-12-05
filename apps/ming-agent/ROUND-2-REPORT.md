# Ming Agent Round 2 交付报告

2026-11-21，已按 Round 3 校准。Lead 在宿主机补装了 Pi 和编辑器的 npm 依赖，并在验收 venv 中提供了 WebSocket 15.0.1。Pi 安装、WebSocket 协议和编辑器前端构建测试全部通过。Linux Electron 二进制安装仍需在目标构建机验证。

## 改动文件完整路径

- `/Users/mac/ming-os/apps/ming-agent/.pi/settings.json`
- `/Users/mac/ming-os/apps/ming-agent/.pi/extensions/ming-apps.ts`
- `/Users/mac/ming-os/apps/ming-agent/.pi/extensions/ming-permissions.ts`
- `/Users/mac/ming-os/apps/ming-agent/app-editor/editor-ui.js`
- `/Users/mac/ming-os/apps/ming-agent/app-editor/editor.css`
- `/Users/mac/ming-os/apps/ming-agent/app-editor/index.html`
- `/Users/mac/ming-os/apps/ming-agent/app-editor/main.mjs`
- `/Users/mac/ming-os/apps/ming-agent/app-editor/preload.cjs`
- `/Users/mac/ming-os/apps/ming-agent/bin/install-system.sh`
- `/Users/mac/ming-os/apps/ming-agent/bin/launch.mjs`
- `/Users/mac/ming-os/apps/ming-agent/bin/pi`
- `/Users/mac/ming-os/apps/ming-agent/lib/mobile.mjs`
- `/Users/mac/ming-os/apps/ming-agent/lib/permissions.mjs`
- `/Users/mac/ming-os/apps/ming-agent/README.md`
- `/Users/mac/ming-os/apps/ming-agent/ROUND-2-REPORT.md`
- `/Users/mac/ming-os/assets/agent-capabilities.json`
- `/Users/mac/ming-os/assets/ming-agent-bridge.py`
- `/Users/mac/ming-os/assets/ming-agent-core.py`
- `/Users/mac/ming-os/assets/ming-agent-runtime.py`
- `/Users/mac/ming-os/assets/ming-agent-service.py`
- `/Users/mac/ming-os/assets/ming-agent.py`
- `/Users/mac/ming-os/modules/03_desktop.sh`
- `/Users/mac/ming-os/modules/08_settings_hub.sh`
- `/Users/mac/ming-os/tests/test_ming_agent_cli.py`

## Round 3 改动文件完整路径

- `/Users/mac/ming-os/apps/ming-agent/bin/install-system.sh`
- `/Users/mac/ming-os/apps/ming-agent/README.md`
- `/Users/mac/ming-os/apps/ming-agent/ROUND-2-REPORT.md`

系统安装器检查 Linux Electron 可执行文件和 `path.txt`，需要时直接执行包内安装器。安装失败或产物不完整会在构建编辑器前输出中文错误并退出。构建机可通过 `npm_config_registry`、`ELECTRON_MIRROR` 和 `ELECTRON_CACHE` 指定下载源和预置缓存。设置 `npm_config_registry` 时，npm 会将锁文件中的仓库主机替换为所选仓库。已合并的镜像校验仍要求 Electron 可执行文件。

## Lead 验收证据

Lead 在宿主执行 `npm install`，并在编辑器目录执行 `npm install` 和 `npm run build`。`dist/` 生成 `editor-ui.js`（约 8.2 MB）、`editor.worker.js`、`editor-ui.css` 和 codicon 字体。Lead 执行 `./bin/pi --version` 得到 `1.6.0`，执行 `./bin/pi --check` 得到下列输出。

```text
Ming extension OK (create_app, edit_app, get_task_status, list_tasks, preview_app, read, rerun_task); shell disabled.
```

Lead 用 `/tmp/ming-verify-venv/bin/python` 执行下方联合测试命令，得到 `41 passed in 2.48s`。Lead 已合并 Agent 和 Browser 的镜像校验补丁，`bash -n build_onion_os.sh` 和校验门 Python 块编译均通过。

## Round 3 自检命令和关键输出

| 命令 | 结果 |
|---|---|
| `bash -n apps/ming-agent/bin/install-system.sh`、`bash -n build_onion_os.sh`、`sh -n apps/ming-agent/bin/pi` | 通过。 |
| `node --check` 分别检查 `apps/ming-agent/bin/launch.mjs`、`app-editor/main.mjs`、`app-editor/editor-ui.js`、`app-editor/preload.cjs` 和 `app-editor/node_modules/electron/install.js`，其中 `app-editor/` 位于 `apps/ming-agent/` 内 | 通过。 |
| 在 `apps/ming-agent` 中为 `MING_AGENT_STATE_DIR` 设置沙箱内临时目录，执行 `./bin/pi --version`、`./bin/pi --check` | `1.6.0`，`Ming extension OK`，工具清单与 Lead 结果一致。 |
| 同一环境执行 `./bin/pi --print '只回复 MING_OK'` | `SiliconCloud key unavailable. Check Baiwork or set SILICONFLOW_API_KEY.` |
| `/tmp/ming-verify-venv/bin/python -m pytest tests/test_ming_agent_*.py -q` | `33 passed in 1.44s`，零跳过。 |
| `/tmp/ming-verify-venv/bin/python -m pytest tests/test_ming_ai_dbus.py tests/test_ming_sentinel_dbus.py tests/test_ming_browser.py tests/test_ming_agent_pi_tasks.py tests/test_ming_agent_pi_permissions.py tests/test_ming_agent_pi_mobile.py tests/test_ming_agent_pi_apps.py tests/test_ming_agent_pi_config.py tests/test_ming_agent_pi_install.py tests/test_ming_agent_cli.py -q` | `41 passed in 2.71s`，零跳过。 |
| `/tmp/ming-verify-venv/bin/python -` 在临时目录提取并执行安装器的 Electron 分支，用模拟 `install.js` 覆盖产物和退出码组合 | 已就绪、缺路径文件、缺二进制均得到 `exit 0`。安装报错、空二进制、安装成功却没有产物均得到 `exit 1` 和中文错误。 |
| `git diff --check` | 通过。 |

## 未验证项目

- 当前主机为 macOS，目标 Debian chroot 的实际 Electron 下载、预置 Linux 缓存命中、Electron GUI 和首次 ISO 真机启动仍待验证。宿主编辑器前端构建和模拟安装分支均已通过。
- Lead 后续已在宿主完成真实对话。Round 4 保留了原始输出，并记录修复后的沙箱复跑结果。

## Lead 待决事项

- 确定首台 Debian 构建机使用可达下载镜像还是预置 Electron 离线缓存。

旧 Python 和能力清单源码在首次 ISO 真机验收通过后删除。

## Round 4 模型匹配

Lead 在宿主实际执行以下命令，SiliconCloud 返回了 `MING_OK`。

```text
$ cd apps/ming-agent && ./bin/pi --print '只回复 MING_OK'
Warning: No models match pattern "ming-siliconcloud/*"
MING_OK
```

结论 **A**。这是模型范围配置错误。Pi 1.6.0 在 [`dist/core/model-resolver.js:249`](node_modules/@earendil-works/pi-coding-agent/dist/core/model-resolver.js#L249) 识别通配符，在 [`dist/core/model-resolver.js:268`](node_modules/@earendil-works/pi-coding-agent/dist/core/model-resolver.js#L268) 用 `minimatch` 比较 `provider/id`，并在没有匹配时报警。`*` 无法跨过 `Qwen/Qwen3.5-4B` 中的 `/`。Pi 仍能完成 Lead 的请求，因为 [`dist/main.js:405`](node_modules/@earendil-works/pi-coding-agent/dist/main.js#L405) 独立解析 `--provider` 和 `--model`，解析器会按 provider 限定候选。OpenAI 兼容客户端从选中的模型读取 [API 地址](node_modules/@earendil-works/pi-ai/dist/api/openai-completions.js#L544) 和 [请求模型 ID](node_modules/@earendil-works/pi-ai/dist/api/openai-completions.js#L564)。

修复将 `--models` 设为完整的 `ming-siliconcloud/Qwen/Qwen3.5-4B`。对话和 `--check` 都会读取 Pi 实际注册的模型并校验 provider、ID、API 类型和地址。配置中的 provider 拼错、模型写成通配符或本地模型未正确注册都会报错。一个完整但不存在的远端模型 ID 会交由 SiliconCloud 拒绝，启动器仍使用请求的 ID。

- `/Users/mac/ming-os/apps/ming-agent/bin/launch.mjs`
- `/Users/mac/ming-os/apps/ming-agent/lib/siliconcloud.mjs`
- `/Users/mac/ming-os/apps/ming-agent/README.md`
- `/Users/mac/ming-os/apps/ming-agent/ROUND-2-REPORT.md`
- `/Users/mac/ming-os/tests/test_ming_agent_pi_config.py`

| Round 4 验收命令 | 结果 |
|---|---|
| 在 `apps/ming-agent` 用 `node --input-type=module` 调用已安装 Pi 的 `resolveModelScopeWithDiagnostics` | 旧范围 `models=[]`、`diagnostics=["no-match"]`。完整范围 `models=["Qwen/Qwen3.5-4B"]`、`diagnostics=[]`。 |
| `/tmp/ming-verify-venv/bin/python -m pytest tests/test_ming_agent_pi_config.py -q` | `6 passed`。模拟 HTTP 传输捕获了真实 Pi CLI 生成的请求，确认目标为 SiliconCloud 的 `/v1/chat/completions`，请求体模型为 `Qwen/Qwen3.5-4B`。模拟响应输出 `MING_OK`，且没有匹配警告。 |
| `/tmp/ming-verify-venv/bin/python -m pytest tests/test_ming_agent_*.py -q` | `34 passed in 2.36s`。 |
| `./bin/pi --print '只回复 MING_OK'` | 从 `apps/ming-agent` 使用沙箱可写的 `MING_AGENT_STATE_DIR` 运行。输出 `SiliconCloud key unavailable. Check Baiwork or set SILICONFLOW_API_KEY.`，退出码 1。 |
| `./bin/pi --check`、`node --check bin/launch.mjs`、`node --check lib/siliconcloud.mjs` | 通过。 |

修复后的 SiliconCloud 实网复跑仍待验证。本次沙箱无法解析 Keychain 凭据。Lead 的结果证明旧版的实网链路已通，本轮模拟传输验证了修复后的匹配和请求路由。
