# Round 2 增量：Pi 真装起来 + 替换老 Agent（2026-11-21，Lead 派单）

## 我刚验收了你上一轮的产出（诚实结论）

**做好的**：`apps/ming-agent/README.md` 写得很实（含 key 来源、审批纪律、手机通道边界）；
扩展从 4 个变 5 个（新增 `ming-agent.ts`）；`lib/` 六个模块、`mobile-server.py`、`app-editor/` 都在。

**没做到的（我自己的 venv 跑的，不是听你说的）**：

```
/tmp/ming-verify-venv/bin/python -m pytest tests/test_ming_agent_*.py tests/test_ming_ai_dbus.py ...
1 failed, 28 passed, 2 skipped
```

1. **`tests/test_ming_agent_pi_install.py::test_local_pi_installation` 红**：
   `apps/ming-agent/node_modules/.bin/pi` 不存在 → **Pi 根本没装**，`./bin/pi` 跑不起来。
   所以「阶段 1 验收：pi 能启动 TUI 并正常对话」这条**至今没有实际证据**。
2. **`test_ming_agent_pi_mobile.py` 被 skip**：`No module named 'websockets'`。
3. **`test_ming_agent_pi_apps.py` 被 skip**：`Editor dependencies not installed`（`app-editor` 的 electron/monaco 没装、没 build）。

本机 `node v26.9.0`、`npm` 都在，`npm install` 是能跑的。**跳过不是通过。**

## 本轮必须做的 4 件（按顺序）

### 1. 把 Pi 真装上，让 3 个红/skip 变真跑

- `cd apps/ming-agent && npm install`（`@earendil-works/pi-coding-agent` 1.6.0）
- 验证 `./bin/pi --version` 与 `./bin/pi --print '只回复 MING_OK'` 真出结果（若 SiliconCloud key 不可用，
  就证明「启动/扩展加载」通过而「真实对话」因 key 不可用未验，并说清区别）
- 装 `websockets`（建 venv 或 `pip install --user --break-system-packages`，把命令写进 README）
- `npm --prefix app-editor install` + `npm --prefix app-editor run build`
- **不许改断言、删测试、加 skip 来凑绿**

### 2. Pi 替换老 Agent（用户 2026-11-21 明确决定，最高优先级之一）

老实现是 `assets/` 下 5 个 Python（1346 行）+ `agent-capabilities.json`，装成
`/usr/local/bin/ming-agent`、`ming-agent-runtime`、`ming-agent-bridge`、`ming-agent-service`、
`/usr/lib/systemd/user/ming-agent.service`，D-Bus 名 `org.mingos.Agent1`，要求 `FOREGROUND_ASSIST = False`。

我已经查清爆炸半径：**`desktop/` 里没有任何代码引用 `org.mingos.Agent1`**，
所以替换只涉及 `assets/`、`modules/03_desktop.sh`(331/431-433/478-479)、`modules/08_settings_hub.sh`(117-122)、
以及 `build_onion_os.sh:2927-2951` 的校验门。没有 UI 会因此崩。

要求：
- 让 **Pi 版成为唯一「个人助理」**：`/usr/local/bin/ming-agent` 由 Pi 版提供（shim 或直接装），
  老的 4 个 py 要么删、要么明确标 deprecated 并写移除时间
- 老 `org.mingos.Agent1` 的能力（`ForegroundGrantManager`、受控前台、无 shell 能力）：
  能由 Pi 扩展等价提供的就提供；不能的就明确记「废弃 + 影响」
- 同步改 `modules/03_desktop.sh`、`modules/08_settings_hub.sh`
- **`build_onion_os.sh` 本轮不许改**：把你需要的校验门改动写成可粘贴补丁块（标明原行号/插入位置）放进报告，
  Lead 负责合并；门本身不许删、不许改成恒真

### 3. 前端归你（用户 2026-11-21 决定）

`app-editor` 的 Electron 界面、侧边栏、预览沙箱都由你完成并交付，
不再有「Claude 写前端」的分工。沙箱纪律：iframe sandbox + MessagePort 版本化协议，小程序碰不到系统敏感路径。

### 4. 交付报告（照这个格式，缺一项不算交付）

- 改动文件完整路径清单
- 每条验收命令 + 关键输出（含我上面那 3 个红/skip 的**现在状态**）
- 明确列出「没验证」和为什么
- 需要用户拍板的决策（列出来，不要自己拍）

## 写入边界

- 你独占：`apps/ming-agent/**`、`assets/ming-agent*.py`、`assets/agent-capabilities.json`、
  `modules/03_desktop.sh`、`modules/08_settings_hub.sh`、`tests/test_ming_agent_*.py`
- **不许改**：`build_onion_os.sh`（Lead 合并补丁）、`modules/02_apps.sh`、`modules/09_ai_services.sh`、
  `apps/ming-browser/**`、`system/**`
- 改前 `git status --short`，改完 `git diff --stat` 报给我
