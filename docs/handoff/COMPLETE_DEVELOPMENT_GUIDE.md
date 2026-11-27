# Ming OS 完整开发交接文档

**最后更新**：2026-11-21（含第 0.3 节实测状态；第 2 章的状态描述已过时，以 0.3 为准）  
**用途**：供 Codex/Claude/DeepSeek 等 AI 代理接手开发任务时使用

---

## 0. 文档使用说明

### 0.1 约束力与来源标记

每条结论带来源标记，标记决定约束力：

- **[用户定]** — 用户明确说过或同意，硬约束，改动前必须问用户
- **[建议·未反对]** — 助手提出用户未反对，按此推进，冲突时回头问
- **[待定]** — 无结论，不要当成已决定的事实现
- **[实测]** — 机器上跑出来的事实，附日期
- **T** — 有直接代码/端点/文件证据（来自 Muse 报告）
- **S** — 产品自述文案，反映设计意图（来自 Muse 报告）
- **I** — 基于证据的推理，可能错误（来自 Muse 报告）
- **U** — 无证据，不得当作事实使用（来自 Muse 报告）

### 0.2 引用规则

- 引用 Muse 断言时必须带 ID，如「权限判定独立于 agent 进程（PERM-001, T）」
- 置信度为 `U` 的内容不得作为事实使用
- 需要落地实现建议时，只采用置信度 `T` 的结构性事实

---

## 0.3 当前实测状态（2026-11-21 09:40，Lead 核对）

> **要交接给别人？先读 [`HANDOFF-2026-11-21.md`](HANDOFF-2026-11-21.md)**：
> 里面有一次会话的全部上下文、在跑的构建、清理清单和待补件。本节只是状态摘要。

本节优先于第 2 章的描述。第 2 章写的是「要做什么」，本节写「已经到哪一步、证据是什么」。

### 0.3.1 长期会话登记（每项目一个，用户 2026-11-21 决定）

| 项目 | 会话 | 模型/路由 | 状态 |
|---|---|---|---|
| 系统层 | `codex/ming-system` | gpt-6.2-sol / xzz-7 | 本轮完成 |
| 个人助理 | `codex/ming-agent-phase1` | gpt-6.2-sol / xzz-7 | 本轮完成主体，Electron 待收口 |
| 浏览器 | `codex/ming-browser` | gpt-6.2-sol / xzz-7 | 本轮完成，作用域语义待核实 |

派单方式：`bai chat ask codex <name> "<消息>" --brief-file <path>`。
**两个实测坑**：① macOS 没有 `setsid`，用工具的后台任务或 `nohup`；② `bai` 的 positional message
必须紧跟 engine+name，写成 `bai chat ask codex ming-system --brief-file X "消息"` 会报
`unrecognized arguments`。前端后端本轮统一交 Codex（不再拆 Claude 前端）。

### 0.3.2 已完成并有证据

**系统层（ming-ai + ming-sentinel）**
- 服务代码 `system/ming-ai/ming-ai`(138 行)、`system/ming-sentinel/ming-sentinel`(152 行)
- 新增 `modules/09_ai_services.sh`，并加入 `build_onion_os.sh` 的模块清单（顺序 08 → 09 → 07_finalize）
- 4 处构建校验门：`os.ming.AI1` / `os.ming.Sentinel1` / `RequestPermission`+`SetPolicy` / user unit 不得带 `WantedBy=`
- `system/ming-*` 已进构建输入哈希与 symlink 扫描；chroot 暂存已覆盖
- key 解析链：`MING_SILICONFLOW_KEY` → `~/.config/ming/secrets.env`(强制 0600) → `config.json` 的 `siliconflow.key`
  → 命中 `key_ref` 但解析不到时**明确报错**（此前真机上必然拿到 None）
- 证据：`pytest tests/test_ming_ai_dbus.py tests/test_ming_sentinel_dbus.py` → **10 passed**（Lead 复跑）；
  `bash -n` 通过；构建 gate 的 Python 块 `py_compile` 通过

**个人助理（Pi 替换完成）**
- Pi `@earendil-works/pi-coding-agent` **1.6.0** 已装；`./bin/pi --version` → `1.6.0`
- `./bin/pi --check` → `Ming extension OK (create_app, edit_app, get_task_status, list_tasks, preview_app, read, rerun_task); shell disabled.`
- **真实对话已实测通过**（Lead 在宿主跑，不是听子代理说的）：
  `./bin/pi --print '只回复 MING_OK'` → stdout 只有 `MING_OK`，**stderr 为空**，exit 0
- 修掉一个会静默跑错模型的缺陷：`--models ming-siliconcloud/*` 里的 `*` 跨不过模型 id 中的 `/`
  （Pi 1.6.0 用 minimatch 匹配 `provider/id`），导致模型范围为空、只留一条 warning；
  已改为完整引用 `ming-siliconcloud/Qwen/Qwen3.5-4B`，并在启动前核对 provider/model/api/baseUrl
- `app-editor` 依赖已装、`npm run build` 产出 `dist/`（`editor-ui.js` 8.2MB、`editor.worker.js`、css、codicon）
- **老 Agent 已退役**：`modules/03_desktop.sh` 不再安装老 4 个 py，`modules/08_settings_hub.sh` 删除
  `ming-agent-service` 与 unit/wants 链接；`build_onion_os.sh` 的门重写为 Pi 版（要求 Pi 1.6.0、
  `launch.mjs` 的 `--no-builtin-tools` 等 marker、`os.ming.Sentinel1`、预览沙箱、editor dist），
  并新增「退役入口不得存在」的反向检查
- 证据：`pytest`（10 个相关测试文件）→ **42 passed, 0 skipped**（原「1 失败 2 跳过」已消失）

**能力边界与"不许编造"（Lead 验收发现的缺陷，已修并复验）**
- 缺陷：shell 被禁用时模型会**编造命令输出**。实测 `stat -f %m README.md`：真实值 1795213349，
  修复前模型返回 `1144775` 并编了个「六进制文件大小」的解释
- 根因：launcher 传 `--no-builtin-tools`，普通对话里模型根本不知道 shell 不可用；
  TUI 的 `!`/`!!` 才走拒绝处理器（exit 126）
- 修法：`.pi/system-prompt.md` 注入能力边界与禁止编造条款；测试直接拦截 Pi 发出的 HTTP 请求，
  断言 6 条规则在 system 消息里、且提示里的工具清单与 `payload.tools` 完全一致
- 复验（Lead，真网络）：同一提示现在返回 `我无法执行命令。`，**没有任何伪造数字**；`echo hi` 同样被正确拒绝
- 注意：这是系统提示约束，不是硬保证；README 已如实写明这一点

**4GB 底线的实测数据（2026-11-21，arm64 Mac 8GiB，非目标机）**
- Pi 子进程峰值 RSS：空闲 138.2 MiB / 一次模拟流式对话 136.8 MiB
- Node 启动器峰值：171.6 / 146.0 MiB（两个进程峰值不一定同时出现，不能相加）
- 编辑器启动前做内存预算：可用 <600 MiB 直接拒绝并给中文提示（Linux 读 /proc/meminfo）
- 结论：**4GiB + 机械盘不建议 Pi、浏览器、编辑器三者同时开**；Electron 启动后 RSS 未测

**预览/流式/审批的第三轮对齐（2026-11-21）**
- 预览通道：v2 逐帧密钥 + `event.source`/`origin` 校验；子帧侧补了 `preview-client.mjs` 注入 shim。
  **真 Electron 离屏自检已通过**：正例 `{"ok":true,"result":{"apiVersion":2,"mode":"preview"},"elapsedMs":802}` exit 0，
  反例 `{"ok":false,"error":"Preview rejected a request without a frame secret."}` exit 1
- Electron 二进制：npm 的策略跳过了 postinstall，用
  `ELECTRON_MIRROR=https://npmmirror.com/mirrors/electron/ node node_modules/electron/install.js` 装好
- AI 流式：`os.ming.AI1` 新增 `Stream(prompt,options)->stream_id` + `StreamDelta/StreamDone/StreamError`，
  并发上限 4、终态只发一次、活跃流豁免空闲退出；浏览器侧边栏消费增量逐段追加
- 审批：按操作类型渲染（写入/删除/命令/网络）；新增 audit 表 + `--audit`；新增 snooze +
  `--snoozed/--unsnooze`，到期后下一次匹配请求重问
- 验收：`pytest` system 43 passed / browser 20 passed / agent 41 passed；全仓 0 失败

**构建门的功能性验证（Lead 做，不只编译）**
- 我把 gate 里的 helper + 新 agent 门抽出来，用合成 rootfs 实跑：
  ① 正常合成 rootfs（4 个可执行文件由非 root 持有）→ 只报 4 条 uid 归属错误，其余全过；
  ② 删掉 `app-editor/dist/editor-ui.js` → 新增 `missing or empty …editor-ui.js`；
  ③ 塞回退休入口 `usr/local/bin/ming-agent-runtime` → 新增 `legacy Ming Agent entry is present: …`
- 结论：符号链接解析、缺失检测、退役反向检查三条路径都真的会拦，不是只有语法能过

**浏览器（AI 扩展真进镜像）**
- 新增 `apps/ming-browser/build-xpi.sh`、`verify-image.py`；`install.sh --image` 无 xpi 时自动打包
- 扩展装到系统作用域 `/usr/share/mozilla/extensions/{ec8030f7-…}/ming-browser@ming-os.xpi`
- 签名依据（已按 Debian 源码核对）：`firefox-esr/debian/browser.mozconfig.in` 含
  `--with-unsigned-addon-scopes=app,system` 与 `--allow-addon-sideload`
- `firefox-policy.json` 补回了 `DisableSetDesktopBackground` / `NoDefaultBookmarks` / `PromptForDownloadLocation`
- 侧边栏改为中文优先、正文 18px、按钮 ≥44px
- 证据：Lead 用 `DESTDIR` 独立暂存安装复验通过（xpi + 两份 policies + native host + D-Bus 激活 + .desktop），
  `verify-image.py` 通过；`ming-ai.xpi` 内 7 文件、`id=ming-browser@ming-os`、MV2；
  `pytest tests/test_ming_browser.py` → **11 passed**

- 构建门合并：agent 的 `build_onion_os.sh` 补丁与 browser 的 `lead-image-gate.patch` 已由 Lead 合并，
  `bash -n build_onion_os.sh` 通过。

**浏览器作用域（Lead 按 Mozilla ESR140 源码独立复核）**
- `/usr/share/mozilla/extensions/<app-id>` 在 `XPIProvider.sys.mjs` 里映射为 `KEY_APP_SYSTEM_SHARE`，
  其 scope 是 `AddonManager.SCOPE_SYSTEM`；`AddonManager.sys.mjs:4154-4160` 给出
  `SCOPE_PROFILE:1 / SCOPE_APPLICATION:4 / SCOPE_SYSTEM:8`
- 因此 `enabledScopes=13`(1+4+8) 含 SYSTEM；`autoDisableScopes=7`(1+2+4) **不含** SYSTEM →
  系统作用域装的 Ming AI 扩展**不会被自动禁用**；`startupScanScopes=8` 正是 SYSTEM
- 且 `XPIProvider.sys.mjs` 在 buildId 变化/无 XPIStates 时会把 `startupScanScopes` 置为 `SCOPE_ALL`，
  全新 profile 首次启动必然全扫，不会漏掉系统目录

### 0.3.3 明确未验证（不要当成通过）

- 完整镜像构建、ISO 启动、安装到真机
- Debian 13 真机上的用户会话 D-Bus 激活、GTK4 审批对话框、`sentinel.db` 策略落盘
- Firefox ESR 真实加载本扩展、侧边栏显示、浏览器→Native Messaging→`os.ming.AI1` 端到端
- Electron 界面可视验收、渲染进程隔离端到端
- 4GB 内存 + 机械盘的手感与底线机验收（老打印机、老核显）

### 0.3.6 回归证据（2026-11-21 01:4x，Lead 实跑）

```
$ PYTHONPATH="$PWD/tests" python -m pytest tests/ -q --import-mode=importlib
1825 passed, 127 skipped, 4664 subtests passed in 27.49s
```

全仓 0 失败。中途发现并修掉一处合并回归：构建脚本的 symlink 守卫为了跳过
`node_modules/**`（那里 `.bin/*` 全是符号链接）加了 prune，而
`tests/test_build_script_contracts.py` 原来把整行 find 写死了 → 已改成断言意图
（仍要求 `find -P` + `-type l -print -quit` + 失败 `return 1`，并新增 prune 路径必须覆盖
`node_modules` / `app-editor/node_modules` / `app-editor/dist`）。

**欠账**：`tests/test_ming_agent_bridge.py`、`test_ming_agent_runtime.py`、`test_ming_agent_service.py`、
`test_ming_agent_store_bridge.py` 仍在测资产目录里的旧实现（现在都是 deprecated 但测试仍绿）。
删除旧 `assets/ming-agent*.py` 时必须同步删除这四个测试文件。
- Electron 依赖在 **Debian 构建机**上的真实下载（macOS 宿主已用 npmmirror 装好并跑通离屏自检；
  `install-system.sh` 已支持 `ELECTRON_MIRROR` / `ELECTRON_CACHE`，但未在 Debian 跑过）
- `os.ming.AI1.Stream` 的**真实 D-Bus 信号投递**（macOS 无会话 D-Bus，测试用假 bus 覆盖）
- Firefox 侧边栏消费真流式（需 Debian 上真 Firefox ESR + 会话 D-Bus）

### 0.3.4 待拍板

1. **SiliconCloud key 在目标机由谁写入** `~/.config/ming/secrets.env`：目前仓库没有自动写入者，
   文档口径是「账户所有者或受信任的 provisioning operator 写入」。需要定：首次开机引导录入，还是随镜像注入。
2. **timed 授权默认 1 小时**是否符合预期。
3. **构建机网络**：Pi 依赖要 `npm`、Electron 要下载二进制（腾讯云在广州，GitHub 直连会超时），
   需要用 `ELECTRON_MIRROR` / `npm_config_registry` 指到国内镜像或预置离线缓存。
4. **旧 Agent 的 Python 源码删除时点**：当前口径是「首次 ISO 真机验收通过后删除」，不写死日历日期。
5. **默认模型是否从 `Qwen/Qwen3.5-4B` 换掉**：4B 已实测出现过"编造命令输出"。
   会话建议先对照 `Qwen/Qwen3.5-9B`（云端切换、不需要 4GB 客户机本地加载），但**未核实**该账号的
   工具调用支持、延迟与单价，本轮**没有改默认模型**。可用 `MING_SILICONCLOUD_MODEL=...` 临时试。

### 0.3.5 Lead 已代决（可被推翻）

- 浏览器发布默认走 **Debian 系统作用域 + 未签名 xpi**（离线可用、不依赖 Mozilla 账号）；
  保留 `apps/ming-browser/ming-ai.signed.xpi` 覆盖路径，有签名包时优先用签名包。
- 验收环境：`/tmp/ming-verify-venv`（Python 3.12 + pytest 9.2.0）；宿主没有可用的系统级 pytest。

---

## 1. 项目概述

### 1.1 Ming OS 是什么

- **定位**：Debian 13 (trixie) 桌面系统，面向四五十岁电脑小白和老机器
- **硬件底线**：4GB 内存 + 机械硬盘 [用户定]
- **目标用户**：原 Win7 用户，需要文字办公、炒股、看剧、接老打印机
- **产品原则**：按钮化、老机器优先、中文优先、不替用户做危险决定

### 1.2 六个核心应用 [用户定]

1. **个人助理（Ming Agent）** — 基于 earendil-works/pi，类似 Muse 架构
2. **应用商店（Ming Store）** — 50 软件清单 + Wine 兼容层
3. **AI 浏览器** — Firefox ESR + 企业策略 + 自研扩展
4. **Papyrus** — 对标 WPS，PDF/Word/Excel/PPT + 划词 AI
5. **录屏剪辑** — 参考 github.com/laogou717/dogsc，Linux 移植
6. **炒股应用** — 同花顺/东方财富连接器 + AI 生成界面

### 1.3 系统层共享服务 [用户定]

AI 统一放在系统层，六个应用通过 D-Bus 调用：

- **ming-ai**：D-Bus 接口 `os.ming.AI1`，统一管理 SiliconCloud API
- **ming-sentinel**：D-Bus 接口 `os.ming.Sentinel1`，权限审批服务

---

## 2. 技术架构与关键决策

### 2.1 系统层：ming-ai 和 ming-sentinel

参考 Muse 架构断言：

- **ARCH-001** (T) 权限（sentinel）与凭据（authd）为独立服务，agent 所在的 daemon 不能绕过
- **PERM-001** (T) 权限判定独立于 agent 进程
- **PERM-003** (T) 审批支持"修改后放行"
- **PERM-007** (T) 摩擦非均匀（只读不停，不可逆动作停顿）

**ming-ai (os.ming.AI1) 需求**：
- 职责：统一管理 SiliconCloud API，按需启动，空闲退出，断网降级，配额管理
- D-Bus 方法：
  - `Chat(prompt: string, options: dict) -> response: string`
  - `CheckQuota() -> (remaining: int, limit: int)`
  - `GetStatus() -> (connected: bool, error_message: string)`
- 技术栈：Python + dbus-python，systemd user service（Type=dbus），空闲 5 分钟退出
- 禁止：不要常驻大模型进程（4GB 底线），不要实现本地模型

**ming-sentinel (os.ming.Sentinel1) 需求**：
- 职责：独立权限审批，审批队列，授权粒度（一次性/会话级/任务级/限时/永久）
- D-Bus 方法：
  - `RequestPermission(operation: string, details: dict) -> (approved: bool, modified_args: dict)`
  - `SetPolicy(scope: string, operation: string, action: string) -> success: bool`
- 技术栈：Python + dbus-python，GTK4 审批对话框，systemd user service
- 策略存储：~/.config/ming/sentinel.db（SQLite）

**交付标准**：
- 代码结构：`~/ming-os/system/ming-ai/` 和 `~/ming-os/system/ming-sentinel/`
- systemd 集成：user session service，D-Bus 激活
- 测试：`~/ming-os/tests/test_ming_ai_dbus.py` 和 `~/ming-os/tests/test_ming_sentinel_dbus.py`
- 文档：`~/ming-os/system/README.md`

### 2.2 个人助理：Ming Agent（基于 Pi）

参考 Muse 架构断言：

- **EXEC-004** (T) 任务为持久实体，带 `job_id`，可手动触发
- **EXEC-005** (T) 任务与运行分离（一个任务可多次运行）
- **EXEC-006** (T) 活动记录粒度到命令与路径级别
- **NODE-001** (T) 手机端注册协议（device_id、capabilities）

**Pi 项目特点**：
- 最小化、可扩展的 agent harness（TypeScript + Node.js 22.19+）
- 通过 extensions 扩展功能
- 默认不带权限系统、任务持久化（需要通过扩展实现）
- 安装：`curl -fsSL https://pi.dev/install.sh | sh`

**分 5 个阶段开发**：

**阶段 1：Pi 基础环境（30 分钟）**
- 在 `~/ming-os/apps/ming-agent/` 安装 Pi
- 配置 `.pi/settings.json` 连接 SiliconCloud（读取 ~/.baiwork/config.json）
- 验收：`pi` 能启动 TUI 并正常对话

**阶段 2：任务层扩展（1 小时）**
- 实现 `ming-tasks.ts` 扩展
- 监听工具调用事件，记录到 SQLite（tasks/runs/activities 表）
- 提供自定义工具：`list_tasks()`、`get_task_status(job_id)`、`rerun_task(job_id)`
- 数据库 Schema：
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

**阶段 3：权限层扩展（1 小时）**
- 实现 `ming-permissions.ts` 扩展
- 监听工具调用前事件，调用 `os.ming.Sentinel1.RequestPermission()`
- 高风险操作（bash、write_file、delete_file）触发审批
- 审批被拒则阻止工具执行

**阶段 4：手机端消息通道（1.5 小时）**
- WebSocket 服务器（Python，`~/ming-os/apps/ming-agent/mobile-server.py`）
- Pi extension `ming-mobile.ts`，转发手机端请求
- 协议：register、query_tasks、execute
- 验收：用 websocat 模拟手机连接测试

**阶段 5：小程序编辑器（2 小时）**
- Electron 应用（`~/ming-os/apps/ming-agent/app-editor/`）
- Monaco Editor + 实时预览（iframe 沙箱）
- Pi 自定义工具：`create_app()`、`edit_app()`、`preview_app()`
- 沙箱机制：iframe sandbox 属性，MessagePort 消息协议

**交付标准**：
- 代码结构：`~/ming-os/apps/ming-agent/`
- 测试：`~/ming-os/tests/test_ming_agent_*.py`
- 文档：`~/ming-os/apps/ming-agent/README.md`
- **时间目标：总共 6 小时完成五个阶段**

### 2.3 浏览器：Firefox ESR + AI 层

**技术方案** [建议·未反对]：
- Firefox ESR + 企业策略 + 自研扩展（不硬分叉，避免跟进安全补丁）
- AI 调用系统层 `os.ming.AI1` D-Bus 服务

**分 3 步开发**：

**第 1 步：Firefox ESR 基础配置（30 分钟）**
- 企业策略配置文件：`~/ming-os/apps/ming-browser/firefox-policy.json`
- 用户偏好设置：`~/ming-os/apps/ming-browser/user.js`
- 禁用不必要服务（Pocket、推荐等），预配置中文语言包

**第 2 步：AI 扩展开发（2 小时）**
- Firefox WebExtension（Manifest V2）
- 核心功能：页面内容提取、AI 交互侧边栏、D-Bus 集成
- Native Messaging：扩展 ↔ Python 脚本 ↔ D-Bus
- 文件结构：`~/ming-os/apps/ming-browser/extension/` 和 `native-host/`

**第 3 步：桌面集成（1 小时）**
- `.desktop` 文件和应用图标
- 配置默认浏览器设置
- 集成到 Ming OS 应用菜单

**交付标准**：
- 代码结构：`~/ming-os/apps/ming-browser/`
- 测试：`~/ming-os/tests/test_ming_browser.py`
- 文档：`~/ming-os/apps/ming-browser/README.md`
- **时间目标：3.5 小时完成**

### 2.4 应用商店：Wine + 50 软件清单

**技术方案** [建议·未反对]：
- 走 Wine 路线，不自研
- 微信、QQ 用 deepin-wine 适配
- 商店做「已测试的 Windows 程序」分类
- 现有代码：`assets/ming-wine-installer.py`（支持 MSI、32 位、每应用独立前缀）

**50 个软件清单**：

商店侧栏的「精选 50 款」支持离线浏览、按分类筛选和按中英文名称搜索。清单由
`assets/ming-store-catalog/featured.json` 提供；可用 `ming-store --featured` 导出 JSON，
或用 `ming-store --featured --search 微信` 筛选条目及其已配置的来源引用。
有来源的条目在详情中检查本机目录和安装状态；APT 安装取决于当前仓库的可用版本，
厂商与 Wine 入口按各自的安装说明执行。未接入来源的条目仅供浏览，Wine 入口不代表已通过兼容性测试。

- **覆盖**：原有静态 Provider 覆盖清单中的 13 款；现有 23 款配置了静态来源，Telegram 另按本机 Debian AppStream 目录匹配。其余 26 款只列入精选清单，尚未上架。
- **新增来源**：Debian APT 增补 Firefox ESR、Git、MPV、7-Zip 命令行版、Steam；厂商目录增补 Chrome、Edge、VS Code、DBeaver、Obsidian、Zoom 的官网及本地 DEB 入口。厂商软件不会由商店自动下载。
- **Wine 验收**：可筛选「Wine 兼容入口」。微信和 QQ 目前走通用 Wine、使用用户自备安装包；没有配置 deepin-wine。安装器为每个应用分配独立前缀，但没有微信或 QQ 的实机安装、启动及登录记录，暂不标记为「已测试的 Windows 程序」。

| 类别 | 软件（8+10+5+8+7+8+2+2 = 50） |
|---|---|
| **社交（8）** | 微信、QQ、钉钉、企业微信、飞书、腾讯会议、Zoom、Telegram |
| **办公（10）** | WPS Office、LibreOffice、福昕阅读器、网易有道词典、钉钉文档、石墨文档、腾讯文档、金山词霸、Typora、Obsidian |
| **浏览器（5）** | Chrome、Edge、Firefox、360 安全浏览器、QQ 浏览器 |
| **开发（8）** | VS Code、JetBrains Toolbox、Xshell、Navicat、DBeaver、Postman、Git、Docker Desktop |
| **影音（7）** | 网易云音乐、QQ 音乐、爱奇艺、腾讯视频、哔哩哔哩、VLC、MPV |
| **工具（8）** | 百度网盘、迅雷、7-Zip、Everything、Notepad++、Flameshot（截图）、FileZilla、Remmina |
| **游戏（2）** | Steam、WeGame |
| **设计（2）** | GIMP、Inkscape |

### 2.5 Papyrus：PDF 编辑器

**技术方案** [建议·未反对]：
- 不自研办公内核，用现成办公引擎
- 加外壳和划词 AI
- 覆盖 Word、Excel、PDF、PPT

**待定事项**：
- PDF 编辑方案：PDF.js + Canvas（前端重），还是 Poppler + Qt（C++ 重）？

### 2.6 录屏剪辑：DogSC Linux 移植

**原项目**：github.com/laogou717/dogsc
- Swift-based macOS 录屏工具（MIT license）
- 三模块：DogSCApp、RecorderCore、DogSCMCP
- 功能：多源录制、编辑时间线、运镜、字幕、HTML 动效、MCP 集成

**Linux 移植计划**：
- 录制：PipeWire/X11
- 编辑：MLT/ffmpeg
- 字幕：Whisper
- 界面：WebKitGTK

### 2.7 金融应用：连接器 + AI 界面

**技术方案** [建议·未反对]：
- 没有面向个人的同花顺/东方财富官方 MCP
- 建议商店上架网页版或测试过的客户端
- AI 只解读用户自己导出的自选股
- 明确写「不是行情，不能下单」

---

## 3. 开发流程与协作

### 3.1 分工 [用户定]

- **Codex**：写后端
- **Claude**：写前端
- **DeepSeek**：做外包杂活

### 3.2 派单方式

- 主代理负责拆任务、核对结果
- 用 `bai chat new codex <app-name> --brief-file <file> --write` 分发
- **必须使用长期对话（named sessions）** [用户定，2026-11-21]
- 默认只读沙箱，改文件必须显式加 `--write`
- 子代理的回报不能直接信，要自己核对 diff 和原始输出

### 3.3 模型选择

**默认模型**：
- 高档：`gpt-6-astra`（XZZ-7）用于复杂推理、架构设计
- 复杂子任务：`gpt-6.1-sol`（XZZ-7）
- 外包活：DeepSeek（`bai dsh --provider xzz-1`）

**降级顺序** [用户定，2026-10-30]：
```
① xzz-*   →   ② mao-*   →   ③ max-*   →   ④ deepseek-account
```

降级必须记一笔（哪个来源 + 为什么），不要静默降级。

### 3.4 验收标准

子代理说"完成"≠完成。必须：
- 改代码 → 亲自读 diff + 跑测试/构建
- 写文档 → 核对事实与引用
- 调研 → 交叉验证来源
- 批量操作 → 抽样 + 统计对账

验收结论必须写清"验过什么、怎么验的、还有什么没验"。

---

## 4. 基础设施

### 4.1 构建与测试 [实测，2026-11-20]

**腾讯云 Batch**：
- 一键脚本：`./scripts/tencent-batch-build.sh`（2026-11-21 新增，文档 `docs/build/tencent-batch-build.md`）
- 默认 `SA9.LARGE8`（4C8G，约 0.35 元/小时）/ `ap-guangzhou-5` / Debian 13.7 公共镜像，用完即删环境
- 源码走 Gitee 镜像（`bai-sca/ming-os`，私有 + 临时只读部署密钥；克隆秒级）
- 建议 8 核 32GB 起步（`SA9.2XLARGE32`）
- **已知缺口**：产物默认随节点删除，尚未接 COS 上传；release 档缺 Xiahai .deb 与官方目录签名三件套

**测试方案**：
- 腾讯云测试机有 KVM
- 构建后用 QEMU+KVM 起虚拟机做自动验收
- 其中一档限制为 4GB 内存，模拟底线机器
- 老核显、机械盘手感、老 USB 打印机需要真机验收

### 4.2 OTA 更新 [用户定，2026-11-20]

- OTA 源：`https://ming.sca-hub.cn`（备用 `https://ming.scallion.uno`）
- 下载：`https://downloads.sca-hub.cn`
- Minisign 签名，A/B 双分区（`ming-ab-v1`）
- 离线包 schema：`ming.update.bundle.v1`
- **不要用 `git pull` 直接改运行中的系统**

### 4.3 内存与交换 [建议·未反对]

现有配置：
- zram：zstd、优先级 100、默认占内存 50%
- swappiness 按内存分档：≤2600MB 取 80，≤4200MB 取 50，其余 25
- 机械盘识别后切 bfq 或 mq-deadline

**[待定]**：真机验证 zram 与 zswap 是否同时开启（Arch Wiki 建议用 zram 时关 zswap）

### 4.4 桌面现状 [实测，2026-11-20]

- `desktop/` 约 4.8 万行，是真实实现
- 组件：ming-shell（Python + GTK4）、ming-session（C）、ming-wm（C + xcb）
- **硬缺口**：镜像构建还没接入，当前构建产物仍是 XFCE 26.4.2
- 版本号：跳过 26.5，直接发 27.0.0

---

## 5. 关键文件路径

### 5.1 产品文档

- `/Users/mac/ming-os/docs/product/ming-os-product-principles.md` — 产品原则（权威）
- `/Users/mac/Documents/deepseek-harness/default-workspace/muse-frontend-study/Muse-研究报告-Agent版.md` — Muse 架构参考

### 5.2 代码结构

- `/Users/mac/ming-os/system/` — 系统层服务（ming-ai、ming-sentinel）
- `/Users/mac/ming-os/apps/` — 六个核心应用
- `/Users/mac/ming-os/assets/` — 工具脚本（Wine 安装器等）
- `/Users/mac/ming-os/tests/` — 测试脚本
- `/Users/mac/ming-os/desktop/` — 自研桌面（4.8 万行）

### 5.3 配置文件

- `~/.baiwork/config.json` — bai 工具配置（SiliconCloud key）
- `~/.dsh/profiles/desktop/cordis.patch.yml` — DeepSeek Harness 模型路由
- `/Users/mac/.claude/skills/bai-work/SKILL.md` — bai 工具技能文档

---

## 6. 禁止事项清单

### 6.1 系统层

- ❌ 不要改 ~/.baiwork/config.json 的结构
- ❌ 不要在服务里硬编码 API key
- ❌ 不要用 sudo 或 root 权限运行用户会话服务
- ❌ 不要常驻大模型进程（4GB 底线）
- ❌ ming-ai 不要实现本地模型（只走 SiliconCloud）

### 6.2 个人助理

- ❌ 不要改 Pi 的核心代码
- ❌ 不要在扩展里硬编码 API key
- ❌ 不要实现本地 LLM（只走 SiliconCloud）
- ❌ 不要让小程序编辑器能访问系统敏感路径

### 6.3 浏览器

- ❌ 不要硬分叉 Firefox（只用企业策略和扩展）
- ❌ 不要在扩展里硬编码 API key
- ❌ 不要实现自己的网络代理或过滤
- ❌ 不要收集用户浏览历史（隐私优先）

---

## 7. 待定事项

1. ~~目标机器内存~~ — 已定，底线 4GB
2. ~~OTA 方案~~ — 已确认
3. 构建接入：把 `desktop/` 接进 `build_onion_os.sh`
4. zram 与 zswap 是否同时开启（需要真机验证）
5. Gitee 镜像和 COS 桶的准备
6. 桌面布局：Win7 式底部任务栏，还是顶栏加 dock
   - [用户定] dock 在应用全屏后必须自动收起
7. SCA 免费额度具体数额（目前免费用户每月 300 次 Auto，待定）
8. 手机端消息协议格式：JSON 够用，还是要 Protobuf？
9. PDF 编辑方案：PDF.js + Canvas，还是 Poppler + Qt？

---

## 8. 开发时间目标 [用户定，2026-11-21]

**十小时内完成六个应用的第一版**：

| 应用 | 时间目标 | 优先级 |
|---|---|---|
| 系统层（ming-ai + ming-sentinel） | 2 小时 | 最高（其他应用依赖） |
| 个人助理（Ming Agent） | 6 小时 | 高 |
| 浏览器（Firefox ESR + AI） | 3.5 小时 | 中 |
| 应用商店（Wine + 50 软件） | 待定 | 中 |
| Papyrus（PDF 编辑器） | 待定 | 中 |
| 录屏剪辑（DogSC 移植） | 待定 | 低 |
| 金融应用（连接器 + AI） | 待定 | 低 |

---

## 9. 快速启动清单

### 9.1 接手新任务时

1. 读本文档对应章节
2. 确认子代理会话名称（如 `ming-agent`、`ming-browser`）
3. 准备 brief 文件到 `/Users/mac/ming-os/.codex-briefs/<app-name>.md`
4. 启动长期对话：`bai chat new codex <app-name> --brief-file <file> --write`
5. 等待子代理完成后验收：读 diff、跑测试、核对结果

### 9.2 验收检查点

- [ ] 代码结构符合交付标准
- [ ] 测试脚本能跑通（`pytest -v`）
- [ ] 文档完整（README.md + 接口文档）
- [ ] 没有硬编码 API key 或敏感信息
- [ ] 符合禁止事项清单
- [ ] D-Bus 服务能正常激活（系统层）
- [ ] Pi 扩展能正常加载（个人助理）

### 9.3 遇到问题时

1. 先检查子代理输出日志
2. 读 `/private/tmp/claude-502/.../tasks/<task-id>.output`
3. 核对 Muse 报告对应断言（带 ID 引用）
4. 降级顺序：xzz → mao → max → deepseek-account
5. 实在解决不了再问用户

---

## 10. 参考资料

### 10.1 外部文档

- Pi 项目：https://github.com/earendil-works/pi
- Firefox 企业策略：https://github.com/mozilla/policy-templates
- D-Bus Python 教程：https://dbus.freedesktop.org/doc/dbus-python/
- 硅基流动文档：https://docs.siliconflow.cn/api-reference/chat-completions/create

### 10.2 内部文档

- Muse 报告：`~/Documents/deepseek-harness/default-workspace/muse-frontend-study/Muse-研究报告-Agent版.md`
- 产品原则：`~/ming-os/docs/product/ming-os-product-principles.md`
- 系统设计：`~/ming-os/docs/design/ming-system-tiers-and-ai.md`
- 桌面设计：`~/ming-os/docs/design/ming-desktop-*.md`

---

**最后提醒**：
- 所有子代理必须使用长期对话（named sessions）
- 验收是主代理的责任，不能直接信子代理的回报
- 降级必须记录原因，不要静默降级
- 4GB 内存 + 机械硬盘是硬约束，不要忘记性能预算
