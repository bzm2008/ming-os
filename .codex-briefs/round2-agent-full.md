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
# Ming Agent（个人助理）开发 — 基于 Pi 框架

## 背景

Ming Agent 是 Ming OS 的个人助理，类似 Muse 架构，但基于 earendil-works/pi 项目开发（不从零开始）。

**Pi 项目特点**：
- 最小化、可扩展的 agent harness
- TypeScript + Node.js 22.19+
- 通过 extensions 扩展功能
- 默认不带权限系统、任务持久化（需要我们通过扩展实现）

**参考资料**：
- Pi 项目：https://github.com/earendil-works/pi
- Muse 报告：~/Documents/deepseek-harness/default-workspace/muse-frontend-study/Muse-研究报告-Agent版.md

## 你的任务

在 Pi 基础上开发 Ming Agent，分 5 个阶段：

### 阶段 1：Pi 基础环境（目标：30 分钟）

1. 在 `~/ming-os/apps/ming-agent/` 安装 Pi
2. 配置 `.pi/settings.json` 连接 SiliconCloud API（读取 ~/.baiwork/config.json 的 key）
3. 测试基础对话能否正常工作

**验收**：
```bash
cd ~/ming-os/apps/ming-agent
pi  # 能启动 TUI 并正常对话
```

### 阶段 2：任务层扩展（目标：1 小时）

实现 Pi extension `ming-tasks.ts`，参考 Muse P0–P1：

**功能**：
- 监听所有工具调用事件（`pi.on('tool_call_start')`）
- 记录到 SQLite：
  - `tasks` 表（job_id、状态、创建时间）
  - `runs` 表（run_id、job_id）
  - `activities` 表（activity_id、run_id、工具名、参数、结果）
- 提供自定义工具：`list_tasks()`、`get_task_status(job_id)`、`rerun_task(job_id)`

**数据库 Schema**（参考开发计划文档）：
```sql
CREATE TABLE tasks (
  job_id TEXT PRIMARY KEY,
  title TEXT,
  prompt TEXT,
  status TEXT,  -- pending/running/completed/failed
  created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE runs (
  run_id TEXT PRIMARY KEY,
  job_id TEXT,
  started_at TIMESTAMP,
  finished_at TIMESTAMP,
  FOREIGN KEY(job_id) REFERENCES tasks(job_id)
);

CREATE TABLE activities (
  activity_id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT,
  tool TEXT,
  args TEXT,  -- JSON
  result TEXT,  -- JSON
  executed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(run_id) REFERENCES runs(run_id)
);
```

**验收**：
- 执行任意 Pi 命令后，`activities` 表有记录
- 调用 `list_tasks()` 工具，返回任务列表

### 阶段 3：权限层扩展（目标：1 小时）

实现 Pi extension `ming-permissions.ts`，集成 `os.ming.Sentinel1` D-Bus 服务：

**功能**：
- 监听工具调用前事件（`pi.on('tool_call_before')`）
- 对高风险操作（`bash`、`write_file`、`delete_file`）调用 D-Bus `os.ming.Sentinel1.RequestPermission()`
- 如果审批被拒，阻止工具执行（`event.prevent()`）

**参考 Muse 断言**：
- PERM-001：权限判定独立于 agent 进程
- PERM-007：摩擦非均匀（只读不停，不可逆动作停顿）

**验收**：
- Pi 执行 `bash rm -rf /tmp/test`，能触发审批流程（调用 D-Bus，等待响应）

### 阶段 4：手机端消息通道（目标：1.5 小时）

实现手机远程操控功能，参考 Muse §13 NODE-001：

**交付**：
1. WebSocket 服务器（Python，`~/ming-os/apps/ming-agent/mobile-server.py`）
2. Pi extension `ming-mobile.ts`：注册 RPC 端点，转发手机端请求

**协议**（参考 Muse NODE-001）：
```json
// 手机注册
{"type": "register", "device_id": "phone-123", "capabilities": ["view_tasks", "send_command"]}

// 查询任务
{"type": "query_tasks", "filter": "running"}

// 远程执行
{"type": "execute", "command": "open_file", "args": {"path": "/home/user/doc.txt"}}
```

**验收**：
- 用 `websocat` 命令行工具模拟手机连接
- 发送 `query_tasks`，返回任务列表
- 发送 `execute` 命令，Pi 执行对应操作

### 阶段 5：小程序编辑器（目标：2 小时）

实现"创建小程序"功能：

**交付**：
1. Electron 应用（`~/ming-os/apps/ming-agent/app-editor/`）
   - Monaco Editor（代码编辑）
   - 实时预览（iframe 沙箱）
2. Pi 自定义工具：`create_app(name, template)`、`edit_app(app_id, code)`、`preview_app(app_id)`

**沙箱机制**（参考 Muse REL-003）：
- 小程序在 iframe 中运行，sandbox 属性禁用敏感能力
- 消息协议（MessagePort）：小程序调用宿主 API 需通过版本化协议

**验收**：
- 调用 `create_app("hello-world", "basic")`，生成基础 HTML/CSS/JS
- 编辑器打开，能编辑代码
- 实时预览显示效果
- 小程序崩溃不影响编辑器

## 交付标准

1. **代码结构**：
   - `~/ming-os/apps/ming-agent/` — Pi 安装目录
   - `~/ming-os/apps/ming-agent/.pi/extensions/` — 自定义扩展
   - `~/ming-os/apps/ming-agent/mobile-server.py` — WebSocket 服务器
   - `~/ming-os/apps/ming-agent/app-editor/` — Electron 小程序编辑器

2. **测试脚本**：
   - `~/ming-os/tests/test_ming_agent_*.py` — pytest 测试各阶段功能

3. **文档**：
   - `~/ming-os/apps/ming-agent/README.md` — 安装、配置和使用说明

## 禁止事项

- ❌ 不要改 Pi 的核心代码
- ❌ 不要在扩展里硬编码 API key
- ❌ 不要实现本地 LLM（只走 SiliconCloud）
- ❌ 不要让小程序编辑器能访问系统敏感路径

## 验收

完成每个阶段后运行：
```bash
cd ~/ming-os
python3 -m pytest tests/test_ming_agent_*.py -v
```

全部通过后告诉我。如果有技术决策需要确认，先列出来问我。

**时间目标：总共 6 小时内完成五个阶段**
