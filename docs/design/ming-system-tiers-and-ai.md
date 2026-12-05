# Ming OS 系统设计：性能分档与系统 AI 服务

状态：草案，2026-11-20。来源标记含义同 `docs/product/ming-os-product-principles.md` 第 0 节。

## 1. 性能分档

### 1.1 用户定下的约束 [用户定，2026-11-20]

- 最低底线是任意 x86 芯片加 4GB 内存。
- 底线机器默认关闭部分动画和渲染效果。
- 配置高的机器保留动画和渲染效果。

### 1.2 现状 [实测，2026-11-20]

仓库里已有三处各自判断「低配」，标准不一致：

| 位置 | 判断依据 | 结果 |
| --- | --- | --- |
| `assets/ming-session-profile.py`（旧 XFCE 会话用） | `MemTotal ≤ 4096MB` 或 OpenGL 渲染器是 llvmpipe/softpipe | 关合成器、关动画、关 dock 缩放 |
| `desktop/wm/src/composite.c:1375` | 环境变量 `MING_LOW_MEMORY=1`，或启动时 `MemAvailable < 512MB` | 合成器进 `low-memory` 档 |
| `docs/design/ming-desktop-config-schema.md` | 用户手动开关 `appearance.animations` / `shadows` / `transparency` / `blur` | 各自生效 |

问题：`MemAvailable` 是启动瞬间的空闲内存，同一台机器每次开机结果可能不同；旧脚本和新 WM 互不知道对方。

### 1.3 设计 [建议·未反对]

**只分两档**，对应用户的两句话：

| 档位 | 判定（任一满足即为流畅档） |
| --- | --- |
| `lite`（流畅优先） | `MemTotal ≤ 4608MB`（4GB 机器扣掉核显共享后约 3.6–3.9GB，留余量）；或 OpenGL 渲染器是软件渲染；或没有 `/dev/dri` |
| `full`（效果优先） | 其余情况 |

阈值只看总内存和显卡，不看 CPU 代数。CPU 慢主要影响应用启动，不影响合成器的选择。机械盘只影响 IO 调度（`01_base.sh` 已处理），不影响视觉档位。

**唯一的判定点是 `ming-session`**：

1. 会话启动时读 `/proc/meminfo`、探测渲染器，算出档位。
2. 新增配置键 `performance.tier`，取值 `auto` | `lite` | `full`，默认 `auto`。用户手动选的值优先于自动判定。
3. 把结果写进 `$XDG_RUNTIME_DIR/ming/perf-tier`，并以环境变量 `MING_PERF_TIER` 传给 `ming-wm`、`ming-shell`。
4. `ming-wm` 不再自己读 `MemAvailable` 决定档位。`MING_LOW_MEMORY=1` 保留为兼容别名，等价于 `lite`。
5. 运行中内存吃紧时由 earlyoom 处理，不在运行中切换档位，避免界面突然变样。

**两档的差异：**

| 项 | `lite` | `full` |
| --- | --- | --- |
| 界面动画（`appearance.animations`） | 关，所有时长为 0ms | 开 |
| 窗口阴影 | 关 | 开 |
| dock/弹层半透明 | 关 | 开 |
| 背景模糊 | 关 | 关（默认值不变，用户可开） |
| dock 悬停缩放 | 关 | 开 |
| 工作区切换 | `none` | `slide` |
| 合成器 | 开，仅做无撕裂绘制，全屏视频时直接绕过合成 | 开 |

`lite` 档**保留合成器**，这一点和旧脚本不同。原因：目标用户要在大屏看剧，关掉合成器会出现画面撕裂。合成器只在软件渲染时才关（降级矩阵 D1 已覆盖）。这一条要在 4GB 虚拟机和真机上实测内存占用后再定。

**设置页**：在「外观」里给一个三选项「自动 / 流畅优先 / 效果优先」，旁边写一句：「旧电脑选流畅优先，画面更简单，但更快。」单独的阴影、透明开关仍然保留，`lite` 只改它们的默认值，不锁死。

关怀模式（`care.motion`）和分档是两回事：关怀模式是为了看得清，分档是为了跑得动，两者独立叠加。

### 1.4 验收

- 4GB 虚拟机（KVM，`-m 4096`）开机进桌面后，桌面常驻进程总 RSS 要有实测数字，写回本文。
- 同一台机器连续开机 3 次，档位结果一致。
- 设置页手动切换后，重新登录生效。

## 2. 系统 AI 服务 [用户定：放在系统层，2026-11-20]

### 2.1 现状 [实测，2026-11-20]

仓库已有 `assets/ming-agent*.py`（约 1300 行），是「AI 操作电脑」的工具层：
协议 `ming.agent.v1`，按授权范围（`screen.read`、`window.control`、`system.settings` 等）开放操作，
D-Bus 名为 `org.mingos.Agent1`。它不管账户，也不管模型调用。命名和新桌面的 `os.ming.*` 不一致。

### 2.2 设计 [建议·未反对]

拆成两层，都属于系统层：

| 层 | 职责 | 名称 |
| --- | --- | --- |
| 模型层 | SCA 账户登录、令牌保管、模型调用、配额、断网降级 | 新服务 `ming-ai`，D-Bus `os.ming.AI1` |
| 工具层 | AI 能对电脑做哪些操作，以及每项操作的授权 | 现有 agent 代码，改名为 `os.ming.Agent1` |

六个应用只调 `os.ming.AI1`，不直接连任何模型接口。个人助理再额外调 `os.ming.Agent1` 去操作电脑。

**`ming-ai` 的形态：**

- 每个用户一份，跑在会话总线上（令牌属于用户，不属于机器）。
- 按需启动：D-Bus 激活，空闲 5 分钟自动退出。4GB 机器上不常驻。
- 不在本机跑大模型。所有推理走 SCA 站内接口。
- 令牌存进系统钥匙环（Secret Service），不写明文文件。

**接口草案**（冻结前需要和 SCA 接口对齐）：

| 方法/信号 | 用途 |
| --- | --- |
| `Status() → (logged_in, online, quota_left)` | 应用决定 AI 按钮是否可点 |
| `Login()` | 拉起 SCA 登录页（OOBE 里也走这里） |
| `Chat(app_id, messages, options) → request_id` | 对话，结果通过 `Chunk` 信号流式返回 |
| `Rewrite(app_id, text, style) → request_id` | Papyrus 划词改写、生成 |
| `Cancel(request_id)` | 用户关窗口或点停止 |
| 信号 `Chunk(request_id, text, done)` | 流式输出 |
| 信号 `StatusChanged(...)` | 登录、断网、配额变化 |

**断网和未登录时**：`Status` 返回不可用，各应用把 AI 按钮置灰，并提示「需要联网并登录 SCA 账户」。应用本身的非 AI 功能照常可用。

**隐私**：每次调用带 `app_id`。读屏幕、读文件这类操作只经工具层授权，模型层只接收应用主动传进来的文本。

### 2.3 SCA 现有接口 [实测，2026-11-20，读 `~/scallion` 源码与 `docs/MING_TEA_INTEGRATION_2026-09-27.md`]

站点已经有一套给桌面客户端用的接口，铭荼（ming-tea）接过一次。

**登录（设备授权，和电视登录视频网站一样）：**

| 端点 | 用途 |
| --- | --- |
| `POST /api/papyrus/auth/device` | 免登录。返回 `deviceCode`、6 位 `userCode`、`verificationUrl`，10 分钟有效，3 秒轮询一次 |
| `GET /api/papyrus/auth/device/:deviceCode` | 客户端轮询，批准后一次性返回 `token`（主站 JWT，7 天有效）和 `user` |
| `POST /api/papyrus/auth/approve` | 用户在浏览器里点确认。同一出口 IP 可免确认自动批准 |

服务器路由里可以用参数换授权页和客户端名（`server.js` 里铭荼就挂了一份 `/api/ming-tea/...`），Ming OS 可以照样挂一份 `/api/ming-os/...`。

**模型调用：**

| 端点 | 鉴权 | 说明 |
| --- | --- | --- |
| `POST /api/papyrus/llm/chat` | 用户 JWT | 按用户套餐计额度，免费用户只能用 `auto`，每月 300 次 |
| `GET /api/papyrus/llm/quota` | 用户 JWT | 剩余额度 |
| `GET /api/papyrus/llm/models` | 用户 JWT | 按套餐过滤的模型列表 |
| `POST /api/dev-api/v1/chat/completions` | 开发者 API Key | OpenAI 兼容，支持流式。免费用户不能创建 Key |

**建议**：`ming-ai` 走「设备授权拿 JWT + `/llm/chat`」这条，额度按用户算，系统里不放任何站点密钥。
`ming-ai` 内部把请求转成 `/llm/chat` 的格式，对六个应用只暴露 `os.ming.AI1`。

### 2.4 待定

- `/llm/chat` 传 `stream: true` 时会回 `text/event-stream`，但实际是等模型全部生成完，再一次性写出（`routes/papyrus.js` 里 `res.end(result.streamText)`）。用户要干等十几秒才看到字。需要站点改成真流式。
- JWT 只有 7 天有效，站点没有刷新令牌（全站搜不到给用户的 refresh token）。用户一周不用就得重新扫码。需要站点加长期设备令牌，或者接受每周登录一次。
- 免费用户每月 300 次 Auto 是否够六个应用共用。
- 现有 `org.mingos.Agent1` 改名后，是否要保留旧名称一个版本做兼容。
