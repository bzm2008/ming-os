# 本轮增量任务：Ming Agent 收口 + Pi 替换老 Agent（2026-11-21）

## 现状（先读，别重写）

`apps/ming-agent/` 已经有实现，不是空目录：
- Pi 依赖 `@earendil-works/pi-coding-agent` 1.6.0，`bin/pi` + `bin/launch.mjs`
- `.pi/settings.json`（defaultProvider=ming-siliconcloud、模型 Qwen/Qwen3.5-4B）
- `.pi/extensions/`：`ming-tasks.ts`(88)、`ming-apps.ts`(51)、`ming-permissions.ts`(47)、`ming-mobile.ts`(11)
- `lib/`：tasks.mjs(125)、mobile.mjs(97)、apps.mjs(74)、siliconcloud.mjs(48)、permissions.mjs(43)、state.mjs(14)
- `mobile-server.py`(105)、`app-editor/`（Electron：main.mjs、preload.cjs、editor-ui.js、preview-bridge.mjs、preview-security.mjs、preview-protocol.mjs、index.html、editor.css）
- `tests/` 里已有 8 个 `test_ming_agent_*.py`

所以：**阶段 1–5 不要重做**。缺的是收口、替换和文档。

## 1. Pi 版替换老 Agent（用户 2026-11-21 明确决定：pi 替换）

老 Agent 在哪（实测）：
- 源码 `assets/ming-agent.py`(360)、`ming-agent-core.py`(258)、`ming-agent-runtime.py`(307)、`ming-agent-bridge.py`(274)、`ming-agent-service.py`(124)、`app-capabilities.json`
- 安装 `modules/03_desktop.sh:331,431-433,478-479`、`modules/08_settings_hub.sh:117-122`
- 装成 `/usr/local/bin/ming-agent`、`ming-agent-runtime`、`ming-agent-bridge`、`ming-agent-service` +
  `/usr/local/lib/ming-os/ming-agent-core.py` + `/usr/lib/systemd/user/ming-agent.service`
- D-Bus 名 `org.mingos.Agent1`，要求 `FOREGROUND_ASSIST = False`
- `build_onion_os.sh:2927-2951` 有硬校验门，**逐条要求**这些字符串存在：
  `AgentSessionManager`、`foreground_display_rejected`、`-nolisten`+`Xvfb`、`ming.agent.v1`、
  `socket`/`http.server` 不得出现在 bridge、`ForegroundGrantManager`、`capabilities`+`arbitrary_shell`+`foreground`、
  `org.mingos.Agent1`、`FOREGROUND_ASSIST = False`、user unit 不得带 `WantedBy=`

要求：
- 让 **Pi 版成为唯一入口**：`/usr/local/bin/ming-agent` 指向 Pi 版启动器（shim 或直接装），
  老的 4 个 py 若保留只能是过渡，且 README 明确标注 deprecated + 移除时间
- 老 `org.mingos.Agent1` 的能力要么由 Pi 扩展等价提供（推荐：转发到 ming-permissions/ming-tasks），
  要么明确废弃——**废弃就必须同步改那 3 个文件的安装/校验门**，否则构建 fail
- 同步改时要**保留校验门本身**（改成校验新实现），不许直接删门、不许改成永远为真
- 交付里说明：用户升级后会不会看到两个「个人助理」入口（现在会：`ming-agent` 和 Pi 版同名）

## 2. 前端也归你（用户 2026-11-21 决定）

不再有「Claude 写前端」的分工。`app-editor` 的 Electron 界面、侧边栏、预览沙箱都由你写。
沙箱纪律不变：iframe sandbox + MessagePort 版本化协议，小程序不许碰系统敏感路径。

## 3. 缺 README（当前是空的）

`apps/ming-agent/README.md` **不存在**（交付标准要求），必须写：安装、启动、4 个扩展各自做什么、
手机通道协议、key 来源、app-editor 怎么开、已知限制。

## 4. 测试要真跑

本机**没装 pytest**，自己建 venv 或 `pip install --user pytest`，命令写进 README。
`pytest tests/test_ming_agent_*.py` 必须全绿；**不许改断言/删测试/加 skip 凑绿**。
另外给一份手测记录：`pi` 能起 TUI、扩展能加载、`mobile-server.py` 用本地客户端连通一次（websocat 没有就用 python 脚本）。

## 5. 交付时必须回答

- 改动文件完整路径清单
- 每项怎么验证（命令 + 关键输出）
- 哪些没验证、为什么
- 需要用户拍板的决策（列出来，不要自己拍）

## 写入边界（防并发覆盖，硬规则）

另外两个长期会话正在同时改同一个仓库，按文件分工，**越界不要动**：

- **你独占**：`apps/ming-agent/**`、`assets/ming-agent*.py`、`assets/agent-capabilities.json`、
  `modules/03_desktop.sh`、`modules/08_settings_hub.sh`、`tests/test_ming_agent_*.py`
- **本轮不要改 `build_onion_os.sh`**（system 会话独占）。你需要的校验门改动，请写成
  可直接粘贴的补丁块放在交付报告里（标明插入位置：哪个函数/哪一行之后），由 Lead 合并后统一验
- **不要动**：`modules/02_apps.sh`、`apps/ming-browser/**`、`system/**`
- 同一文件改前先 `git status --short` 看一眼，改完再 `git diff --stat` 报给 Lead

## 纪律

- 不许改 Pi 核心代码；不许在扩展里硬编码 key；不许本地 LLM（只走 SiliconCloud）
- 4GB 底线：Electron 编辑器是独立按需启动的程序，不许让它塞进常驻流程
- 原定 6 小时是软目标，宁可超时也不许牺牲上述任一条
