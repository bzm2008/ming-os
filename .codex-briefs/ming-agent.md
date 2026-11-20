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
