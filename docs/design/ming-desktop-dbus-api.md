# Ming Desktop 1.0 — D-Bus 接口规格（`os.ming.*`）

> **状态：冻结契约 v1.0（frozen contract）**
> 本文件定义 Ming Desktop 1.0 在**会话总线**（session bus）上的全部自有接口，以及与 freedesktop 标准接口的对接方式。
> 任何签名、错误码、状态机、幂等语义的变更**必须走提案**：`docs/design/proposals/YYYY-MM-DD-<slug>.md`，
> 经 PM + 接口 owner 签署。客户端与实现方**不得**依赖本文件未列出的行为。

- 总线：**session bus**（`DBUS_SESSION_BUS_ADDRESS`），由 `ming-session` 在拉起任何组件前建立
- 系统总线仅用于 `org.freedesktop.login1`（只读/受限调用），见第 7 章
- 命名规范：总线名 `os.ming.<Area><N>`，对象路径 `/os/ming/<Area>`，接口 `os.ming.<Area><N>`
- 版本策略：接口名带主版本号（`Shell1`）；破坏性变更发布 `Shell2`，旧接口保留至少一个 LTS 周期
- 相关文件：`ming-desktop-ewmh-matrix.md`、`ming-desktop-config-schema.md`、`ming-desktop-ipc-summary.md`

---

## 0. 通用约定

### 0.1 总线名、对象路径与接口一览

| 总线名（well-known） | 提供者 | 对象路径 | 接口 |
|---|---|---|---|
| `os.ming.Shell` | `ming-shell` | `/os/ming/Shell` | `os.ming.Shell1` |
| `os.ming.Session` | `ming-session` | `/os/ming/Session` | `os.ming.Session1` |
| `os.ming.Settings` | `ming-settings` | `/os/ming/Settings` | `os.ming.Settings1` |
| `os.ming.Store` | `ming-store` | `/os/ming/Store` | `os.ming.Store1` |
| `os.ming.Update` | `ming-updated`（系统服务，见 5.0） | `/os/ming/Update` | `os.ming.Update1` |
| `org.freedesktop.Notifications` | `ming-shell` | `/org/freedesktop/Notifications` | `org.freedesktop.Notifications` |
| `org.freedesktop.ScreenSaver` | `ming-shell` | `/org/freedesktop/ScreenSaver` **与** `/ScreenSaver`（兼容别名） | `org.freedesktop.ScreenSaver` |
| `org.freedesktop.login1` | systemd-logind | `/org/freedesktop/login1` | `org.freedesktop.login1.Manager`（只读/受限） |

- 每个对象还必须实现 `org.freedesktop.DBus.Introspectable`、`org.freedesktop.DBus.Peer`、`org.freedesktop.DBus.Properties`。
- 所有对象路径**不含**尾斜杠；所有接口方法均为同步（无 `*Async` 变体）；耗时操作返回后通过信号报告进度。
- 服务必须在总线上声明 `org.freedesktop.DBus.RequestName` 的 `DO_NOT_QUEUE` 标志，并在名字冲突时**退出**而不是排队
  （避免出现两个 `ming-shell` 同时持有接口）。
- 所有服务必须支持 `--replace` 语义：新实例先 `RequestName(REPLACE_EXISTING)`，成功后旧实例收到 `NameLost` 并自行退出。

### 0.2 错误码（统一命名空间）

所有 `os.ming.*` 方法在失败时返回下列错误名之一，`message` 为**面向电脑小白的中文短句**（≤ 40 字，无术语、无堆栈），
详细技术信息放在 `data` 的第一个参数（`s`，供诊断工具读取，UI 不显示）。

| 错误名 | 语义 | UI 表现 |
|---|---|---|
| `os.ming.Error.NotSupported` | 当前构建/硬件不支持该操作 | 灰化入口 + 说明 |
| `os.ming.Error.NotAuthorized` | 调用方无权执行（polkit / 会话所有者校验失败） | 弹出授权对话框 |
| `os.ming.Error.InvalidArgument` | 参数越界/类型不符 | 不应发生；记日志 |
| `os.ming.Error.NotFound` | 目标对象不存在（组件名、包 id、设置键） | "找不到该项" |
| `os.ming.Error.Busy` | 当前状态不允许（已有操作进行中、全屏中、更新中） | "请稍候"或"先关闭全屏应用" |
| `os.ming.Error.Conflict` | 状态冲突（如同时要求 A/B 与回滚） | 说明当前状态 |
| `os.ming.Error.Failed` | 执行失败（含 `data` 详情） | "操作失败，可重试" |
| `os.ming.Error.Cancelled` | 被用户或调用方取消 | 无提示 |
| `os.ming.Error.Unavailable` | 依赖的后端服务未就绪（如 `ming-wm` 未启动） | 降级提示 |

- 错误名必须**稳定**：客户端可以按错误名分支，但不得按 `message` 文本分支。
- 任何方法**不得**因为参数错误而崩溃进程；不得返回未列出的错误名。
- 所有 `data` 参数必须是非空的诊断字符串（可为 `""`），便于 `ming-diagnostic-bundle` 采集。

### 0.3 幂等性与并发总则

| 级别 | 定义 | 要求 |
|---|---|---|
| **I-0 完全幂等** | 重复调用结果与状态完全相同，不产生额外副作用 | 必须可直接重试 |
| **I-1 状态幂等** | 重复调用不改变最终状态，但可能产生一次信号/日志 | 允许重试，客户端需去重信号 |
| **I-2 非幂等** | 重复调用有额外副作用 | 客户端必须自行去重；服务端必须提供 `Busy` 保护 |
| **I-3 事务型** | 有明确开始/结束，重复开始返回 `Busy` | 必须可 `Cancel` |

- 所有方法在**同一对象**上串行处理（单线程主循环或显式 mutex）；跨对象无顺序保证。
- 长操作（`Store1.Install`、`Update1.Start`、`Update1.Rollback`）必须**立即返回**并在后台执行，
  进度通过信号报告；返回值仅表示"已接受"。
- 任何方法在 `ming-wm` 不可用时的行为必须显式定义（见各方法的「降级」列）。

### 0.4 标准属性（`org.freedesktop.DBus.Properties`）

所有 `os.ming.*` 接口必须暴露只读属性：

| 属性 | 类型 | 说明 |
|---|---|---|
| `Version` | `u` | 接口实现版本，当前 `1` |
| `Ready` | `b` | 服务已完成初始化，可以接受调用 |
| `Owner` | `s` | 进程名 + PID，如 `ming-shell/1234` |

- `PropertiesChanged` 信号必须遵守标准签名（`sa{sv}as`）。
- 属性写入一律通过方法，**不**支持 `Properties.Set`（返回 `os.ming.Error.NotSupported`）。

### 0.5 授权模型

| 接口 | 授权要求 |
|---|---|
| `Shell1` | 仅允许同一会话内的进程；`SetDockVisible` 额外要求调用方是 `ming-settings` 或用户显式快捷键（带 `source=user`） |
| `Session1.Lock/Suspend` | 同会话进程即可 |
| `Session1.Logout/Reboot/Shutdown` | **必须**由 `ming-shell` 的确认对话框发起；直接调用返回 `os.ming.Error.NotAuthorized`，除非调用方带 `token`（见 0.5 授权模型） |
| `Settings1.Set` | 只允许**已注册 schema 的键**；键值范围校验在服务端完成 |
| `Store1.Install/Remove` | 必须经用户确认（`ming-store` UI 持有 `token`） |
| `Update1.Start/Rollback` | 系统总线 + polkit `os.ming.update.apply`；`ming-updated` 校验调用方是 `ming-settings` 或 `ming-shell` |

- 会话内调用方识别：比较 `GetConnectionUnixProcessID(sender)` 与会话内允许的 PID 集合（由 `ming-session` 维护并写入
  `/run/user/<uid>/ming/allowed-peers`，模式 `0600`）。**不**使用"谁在总线上"这种弱校验。
- `token` 是一次性凭证：`ming-shell` 生成 UUID，写入 `/run/user/<uid>/ming/tokens/<uuid>`（`0600`，60 s 过期），
  被调服务读取并**立即 unlink**。这保证"确认对话框"与"实际执行"不可被绕过。

---

## 1. `os.ming.Shell1`

- 总线名：`os.ming.Shell`；路径：`/os/ming/Shell`
- 提供者：`ming-shell`（GTK4 进程，持有 dock、顶栏、启动器、OSD、通知守护）
- 消费者：`ming-settings`、`ming-session`、快捷键守护（`ming-wm` 转发）、OOBE、`ming-store`（打开启动器到某分类）、
  第三方应用（打开 OSD）
- 该接口**不**直接操作 X11 属性；需要改 workarea / 激活窗口时由 SHELL 调 `ming-wm` 的内部接口（见 `ming-desktop-ipc-summary.md`）

### 1.1 `ShowLauncher() → ()`

| 项 | 内容 |
|---|---|
| 签名 | 入参无；返回无（`""` → `""`） |
| 语义 | 显示应用启动器（全屏遮罩 + 搜索框 + 应用网格），并把键盘焦点交给启动器的搜索框 |
| 幂等性 | **I-0**：已显示时不做任何事（不重置搜索词、不重播动画、不改变选中项） |
| 前置条件 | `Ready == true`；无锁屏（锁屏时返回 `Busy`） |
| 错误 | `os.ming.Error.Busy`（锁屏中 / 关机确认中 / OOBE 未完成）<br>`os.ming.Error.Unavailable`（`ming-wm` 不可用，无法建遮罩窗口）<br>`os.ming.Error.Failed` |
| 副作用 | 发出 `LauncherVisibleChanged(true)`（仅在状态实际变化时） |
| 降级 | `ming-wm` 不可用 → 启动器仍显示（作为普通窗口），但 ESC 关闭依赖 SHELL 自身 grab |

- **行为细节**：
  - 显示动画 ≤ 180 ms（关怀模式 ≤ 120 ms，见配置文档）；动画期间接受输入（不阻塞）。
  - 打开时**不清空**上次搜索词（保留上下文），但选中项回到第一项。
  - 打开时 `_NET_ACTIVE_WINDOW` **不变**（见 EWMH 2.4）。
  - 必须在 300 ms 内完成首帧（2 GB 机器上允许 500 ms），否则视为性能缺陷。

### 1.2 `HideLauncher() → ()`

| 项 | 内容 |
|---|---|
| 签名 | `""` → `""` |
| 语义 | 隐藏启动器并把键盘焦点还给之前的窗口 |
| 幂等性 | **I-0**：未显示时无操作 |
| 错误 | `os.ming.Error.Unavailable`、`os.ming.Error.Failed` |
| 副作用 | `LauncherVisibleChanged(false)`（仅状态变化时） |

- 焦点恢复必须精确回到打开前的窗口（若该窗口已销毁 → 焦点给当前工作区的第一个窗口；无窗口 → 焦点给 dock 所在屏幕的根窗口）。
- 若启动器是"点击启动项后自动关闭"，关闭动作必须在应用窗口 map **之后**执行（避免焦点闪回桌面）。

### 1.3 `ToggleLauncher() → ()`

| 项 | 内容 |
|---|---|
| 签名 | `""` → `""` |
| 语义 | 可见则 `HideLauncher()`，否则 `ShowLauncher()` |
| 幂等性 | **I-1**：连续调用两次回到原状态（但会发两次信号） |
| 错误 | 同 1.1 |
| 说明 | 这是 **Win 键**的唯一绑定目标；必须处理"按键自动重复"：500 ms 内的重复调用只生效一次（去抖），否则长按 Win 会疯狂闪烁 |

### 1.4 `ShowDesktop() → ()`

| 项 | 内容 |
|---|---|
| 签名 | `""` → `""` |
| 语义 | **切换**"显示桌面"状态（对应 EWMH `_NET_SHOWING_DESKTOP` 0↔1） |
| 幂等性 | **I-1**：toggle 语义，两次调用回到原状态 |
| 前置条件 | 当前工作区无全屏窗口 |
| 错误 | `os.ming.Error.Busy`（存在全屏窗口；理由见 EWMH 2.9）<br>`os.ming.Error.Unavailable`（`ming-wm` 不可用 → **无法实现**，直接返回）<br>`os.ming.Error.Failed` |
| 副作用 | `ming-wm` 写 `_NET_SHOWING_DESKTOP`；SHELL 可在 dock 上反映按下态（通过读 root 属性，不额外发信号） |
| 降级 | `ming-wm` 不可用 → 返回 `Unavailable`，**不得**用"最小化所有窗口"模拟（会丢失还原信息） |

- **不要**新增 `ShowDesktopChanged` 信号：状态以 `_NET_SHOWING_DESKTOP` 为唯一真相，客户端读 root 属性（避免双源）。

### 1.5 `SetDockVisible(b visible) → ()`

| 项 | 内容 |
|---|---|
| 签名 | `b` → `""` |
| 语义 | 设置 dock 的**用户期望可见性**（与"自动隐藏的当前瞬时可见性"是两件事） |
| 幂等性 | **I-0** |
| 错误 | `os.ming.Error.InvalidArgument`（无）<br>`os.ming.Error.NotAuthorized`（调用方不是 settings/快捷键）<br>`os.ming.Error.Failed` |
| 副作用 | dock 窗口 map/unmap；同步 `_NET_WM_STRUT_PARTIAL`（隐藏时全 0）；`ming-wm` 重算 `_NET_WORKAREA`；发出 `DockVisibilityChanged(visible)` |
| 降级 | 无（纯 SHELL 侧操作） |

- **与全屏的交互（硬规则）**：全屏引用计数 > 0 时，`SetDockVisible(true)` 必须**被记录但不生效**——
  保存用户意图，等计数归零后按意图恢复。`DockVisibilityChanged` 只在**实际**可见性变化时发出。
  否则会出现"用户按了显示 dock，但全屏里什么也没发生，退出全屏后 dock 又莫名出现"的困惑。
- 隐藏必须同时把 strut 清零（`0,0,0,0`），且顺序为：先清 strut → 等 `ming-wm` 重算 → 再 unmap 窗口。
  反过来会留下 64 px 空白（真实 bug）。

### 1.6 `ShowOSD(s kind, v value) → ()`

| 项 | 内容 |
|---|---|
| 签名 | `s`（种类）+ `v`（值）→ `""`；完整签名 `"sv"` |
| 语义 | 显示一个短暂的屏幕提示（音量、亮度、工作区切换、键盘布局、飞行模式等） |
| 幂等性 | **I-1**：同一 `kind` 在 300 ms 内的重复调用合并为一次（更新数值，重启计时） |
| 错误 | `os.ming.Error.InvalidArgument`（未知 `kind` 或 `value` 类型不符）<br>`os.ming.Error.Failed` |
| 副作用 | 无持久状态；不写配置文件 |
| 降级 | 无（纯 SHELL 侧绘制） |

**`kind` 取值与 `value` 类型（冻结）**：

| `kind` | `value` 类型 | 范围/语义 | 显示 |
|---|---|---|---|
| `volume` | `u` | 0–100（百分比） | 图标 + 进度条 + 数字 |
| `volume-muted` | `b` | 是否静音 | 静音图标 |
| `brightness` | `u` | 0–100 | 太阳图标 + 进度条 |
| `workspace` | `u` | 0 基索引 | 工作区名（读 `_NET_DESKTOP_NAMES`） |
| `keyboard-layout` | `s` | 布局短名（如 `us`、`cn`） | 键盘图标 + 名称 |
| `airplane` | `b` | 开关 | 飞机图标 |
| `night-light` | `b` | 开关 | 月亮图标 |
| `caps-lock` / `num-lock` | `b` | 开关 | 键盘状态图标 |
| `screenshot` | `s` | 保存路径（绝对路径） | 缩略图 + "已保存" |
| `care-mode` | `b` | 开关 | 无障碍图标 + "关怀模式已开启" |

- 未知 `kind` → `InvalidArgument`（**不得**静默忽略：这是调用方 bug，需要暴露）。
- `value` 类型不符 → `InvalidArgument`（如 `volume` 传 `s`）。
- OSD 显示 1.5 s 后自动淡出；全屏期间仍然显示（用户主动触发），位置在屏幕底部居中、dock 之上 24 px。
- **不得**用 OSD 传递需要用户决策的信息（那些走通知）。

### 1.7 信号

#### `LauncherVisibleChanged(b visible)`

- 触发：启动器实际可见性变化（`ShowLauncher`/`HideLauncher`/`ToggleLauncher`/ESC/点击外部/启动应用）。
- 保证：与 `ShowLauncher` 的返回**顺序无关**（信号可能在方法返回前后到达），客户端必须容忍。
- 不触发：启动器内部页面切换（分类/搜索）不算可见性变化。

#### `DockVisibilityChanged(b visible)`

- 触发：dock **实际**可见性变化（用户切换、自动隐藏进出、全屏进入/退出导致的隐藏/恢复）。
- **不**触发：`SetDockVisible` 因全屏被抑制时（意图变化但实际未变）。
- 客户端（`ming-settings`）用它同步开关状态，但**不得**把它当作用户意图的真相来源——
  用户意图存在 `shell.json` 的 `dock.visible`。

### 1.8 内部方法（不在冻结范围，但需存在）

以下方法由 `ming-wm`/`ming-session` 内部调用，前缀 `_`，**第三方不得使用**，可随时变更：

| 方法 | 签名 | 用途 |
|---|---|---|
| `_NotifyWindowAttention` | `us` → `""` | `ming-wm` 通知"某窗口请求注意"，SHELL 在 dock 上打角标 |
| `_FullscreenCountChanged` | `u` → `""` | 全屏引用计数变化，SHELL 据此隐藏/恢复 dock 与顶栏 |
| `_ShowHungDialog` | `us` → `""` | `ming-wm` 通知"应用无响应"，SHELL 显示非模态提示条 |
| `_LockStateChanged` | `b` → `""` | 锁屏状态变化（SHELL 隐藏 OSD/通知） |

---

## 2. `os.ming.Session1`

- 总线名：`os.ming.Session`；路径：`/os/ming/Session`
- 提供者：`ming-session`（会话守护，systemd --user 的 target 驱动）
- 消费者：`ming-shell`（关机菜单）、`ming-settings`、快捷键守护、OOBE
- 本接口是**唯一**允许发起会话终止动作的入口；任何组件不得直接调 `systemctl`/`loginctl` 做这些事

### 2.1 `Lock() → ()`

| 项 | 内容 |
|---|---|
| 签名 | `""` → `""` |
| 语义 | 立即锁定会话（拉起 `ming-lock` 全屏锁屏层，遮蔽所有输出） |
| 幂等性 | **I-0**：已锁定时无操作 |
| 错误 | `os.ming.Error.Busy`（正在解锁/正在注销）<br>`os.ming.Error.Failed` |
| 副作用 | 锁屏层覆盖所有显示器；调 `org.freedesktop.login1.Session.SetLockedHint(true)`；挂起通知 |
| 降级 | 若 `ming-lock` 启动失败 → 返回 `Failed` 并**立即**回退到 `loginctl lock-session`（由 logind 触发其他锁屏器）；若也失败，弹出不可关闭的提示（不允许"锁屏失败但桌面照常可用"） |

- 必须在 **200 ms** 内出现第一帧锁屏画面（安全要求：不能让内容在锁屏后仍可见）。
- 锁屏期间：通知静默、OSD 静默、启动器不可用、`ShowDesktop` 返回 `Busy`。
- 锁屏层**必须**是 `override_redirect` 且覆盖所有显示器，且不参与 `_NET_CLIENT_LIST`。

### 2.2 `Logout() → ()`

| 项 | 内容 |
|---|---|
| 签名 | `""` → `""` |
| 语义 | 注销当前会话，回到 greetd greeter |
| 幂等性 | **I-2**（不可重试：重复调用会中断注销流程） |
| 前置条件 | 必须携带有效 `token`（见 0.5）；由 `ming-shell` 的"注销确认"对话框生成 |
| 错误 | `os.ming.Error.NotAuthorized`（无 token / token 过期 / 调用方不是 shell）<br>`os.ming.Error.Busy`（有未保存确认的应用）<br>`os.ming.Error.Failed` |
| 副作用 | 5 秒倒计时（可取消）→ 关闭所有应用（先 `WM_DELETE_WINDOW`）→ 停止 user target → greetd 重新拉起 greeter |
| 降级 | 若正常停止失败 → 30 秒后强制终止 user target（记录日志，UI 提示"部分应用未正常退出"） |

- 有应用未响应时：倒计时**暂停**并提示"以下应用没有响应：[列表] [等待] [强制退出]"。
- 注销前必须把会话状态写入 `~/.local/state/ming/session.json`（见配置文档），供下次登录恢复。

### 2.3 `Reboot() → ()`

| 项 | 内容 |
|---|---|
| 签名 | `""` → `""` |
| 语义 | 重启计算机 |
| 幂等性 | **I-2** |
| 前置条件 | 有效 `token`；无进行中的 OTA（`Update1.State().state` 不属于 `{downloading, verifying, staging, rebooting}`，否则返回 `Busy` 并提示"更新正在进行"） |
| 错误 | `NotAuthorized`、`Busy`、`Failed` |
| 副作用 | 同 Logout 的清理流程 → `org.freedesktop.login1.Manager.Reboot(false)` |
| 降级 | `login1` 不可用 → `reboot(8)`（需要 polkit，失败则 `Failed` 并提示用户手动关机） |

### 2.4 `Shutdown() → ()`

| 项 | 内容 |
|---|---|
| 签名 | `""` → `""` |
| 语义 | 关机 |
| 幂等性 | **I-2** |
| 前置条件/错误/降级 | 同 `Reboot()`，底层调用 `login1.Manager.PowerOff(false)` → 回退 `poweroff(8)` |
| 额外 | 关机前必须检查是否有"正在进行的文件复制/安装"任务（`ming-store` 的活跃事务），有则 `Busy` |

### 2.5 `Suspend() → ()`

| 项 | 内容 |
|---|---|
| 签名 | `""` → `""` |
| 语义 | 挂起（睡眠） |
| 幂等性 | **I-2** |
| 前置条件 | 无（不需要 token：低风险且可逆）；但必须检查 `login1.CanSuspend()`，返回 `"no"` 时 `NotSupported` |
| 错误 | `os.ming.Error.NotSupported`（硬件不支持/被 inhibitor 阻止）<br>`os.ming.Error.Busy`（OTA 正在 staging/rebooting）<br>`os.ming.Error.Failed` |
| 副作用 | 先 `Lock()`（安全默认，可通过设置 `session.lock_on_suspend` 关闭）→ `login1.Manager.Suspend(false)` |
| 降级 | `login1` 不可用 → `systemctl suspend`（polkit）→ 失败则 `Failed` |

- 挂起前必须通知 `ming-wm` 清空 ping 计时器（见 EWMH 7.5 规则 7）。
- 恢复后（`login1.Manager.PrepareForSleep(false)`）必须：重置 ping 计时、重算显示器拓扑、刷新通知队列。

### 2.6 `RestartComponent(s name) → ()`

| 项 | 内容 |
|---|---|
| 签名 | `s` → `""` |
| 语义 | 重启指定桌面组件（用于崩溃恢复与设置应用后的"重启外壳"） |
| 幂等性 | **I-1** |
| 允许的 `name` | `shell`、`wm`、`settings`、`store`、`updated`、`notifications`、`dock`（= `shell` 的别名）、`topbar`（= `shell`） |
| 错误 | `os.ming.Error.NotFound`（未知组件名）<br>`os.ming.Error.NotAuthorized`<br>`os.ming.Error.Busy`（`wm` 在有全屏窗口或正在拖动时拒绝）<br>`os.ming.Error.Failed` |
| 副作用 | 停止组件（`SIGTERM`，5 s 后 `SIGKILL`）→ 重新拉起 → 等待 `Ready == true`（最多 10 s） |
| 降级 | 拉起失败 → 返回 `Failed`，`ming-session` 进入降级模式（见 IPC 全景图） |

- **`wm` 的重启是特殊路径**：必须走 `ming-wm --replace`（保持 X 连接与客户端不中断），而不是 kill + 重启。
  kill 会让所有客户端窗口失去 WM（出现无装饰窗口、无法关闭），在小白用户眼里等于"桌面坏了"。
- 重启后必须校验：`_NET_SUPPORTING_WM_CHECK` 有效、`_NET_CLIENT_LIST` 长度与重启前一致（允许 ±0）。
  校验失败 → 返回 `Failed` 并记录到会话日志。

---

## 3. `os.ming.Settings1`

- 总线名：`os.ming.Settings`；路径：`/os/ming/Settings`
- 提供者：`ming-settings`（后端，无 UI）
- 消费者：`ming-shell`（读外观/关怀模式）、`ming-settings` UI、`ming-store`、OOBE、所有自研应用
- 唯一真相：`~/.config/ming/settings.json`（schema 见配置文档）。**任何组件不得直接读写该文件**，一律走本接口
  （`ming-wm` 与 `ming-shell` 例外：它们在启动时读取一次做 bootstrap，之后只走接口）

### 3.1 `List() → as`

| 项 | 内容 |
|---|---|
| 签名 | `""` → `as`（键名数组，形如 `"appearance.theme"`） |
| 语义 | 返回**全部**可用设置键的完整列表（含只读键） |
| 幂等性 | **I-0** |
| 错误 | `os.ming.Error.Failed` |
| 排序 | 按字母序，保证稳定（便于测试与 diff） |
| 内容 | 只返回已注册 schema 的键；不得包含内部键 |

- 键名格式：`<section>.<key>`，小写 + 点分隔，最多两层（`appearance.accent`）。
- `List()` 必须包含当前构建中**所有**支持的键（约 60–90 个），不因默认值未设置而省略。

### 3.2 `Get(s key) → v`

| 项 | 内容 |
|---|---|
| 签名 | `s` → `v` |
| 语义 | 读取一个键的**当前生效值**（已应用默认值/迁移后的值） |
| 幂等性 | **I-0** |
| 错误 | `os.ming.Error.NotFound`（键未注册）<br>`os.ming.Error.Failed`（文件损坏且无法恢复默认） |
| 类型 | 返回值类型必须与 schema 声明的类型**严格一致**（`b`/`u`/`i`/`d`/`s`/`as`），不得用字符串承载数字 |
| 降级 | 配置文件损坏 → 回退到 schema 默认值，`data` 里说明；**不**返回错误（保证桌面可用） |

- `Get` 必须返回 `v` 内层为 schema 类型，而不是 `s`。客户端不得做类型转换。
- 未在文件中出现的键 → 返回默认值（不是 `NotFound`）。

### 3.3 `Set(s key, v value) → ()`

| 项 | 内容 |
|---|---|
| 签名 | `s` + `v` → `""` |
| 语义 | 设置一个键，持久化并立即应用 |
| 幂等性 | **I-0**（设置相同值不产生写盘与信号） |
| 校验 | 服务端必须校验：键存在、类型匹配、值在范围内（见配置文档的范围列） |
| 错误 | `os.ming.Error.NotFound`（未知键）<br>`os.ming.Error.InvalidArgument`（类型或范围不符；`data` 说明期望范围）<br>`os.ming.Error.NotAuthorized`（只读键）<br>`os.ming.Error.Busy`（该键正被其他事务修改）<br>`os.ming.Error.Failed`（写盘失败：磁盘满、权限） |
| 副作用 | 原子写 `settings.json`（临时文件 + `rename` + `fsync`）→ 应用到子系统 → 发 `Changed` 信号 |
| 原子性 | 写盘与应用的顺序：**先应用、后写盘**。应用失败 → 回滚内存值并返回 `Failed`，文件不变。理由：宁可丢设置也不能让桌面处于"文件说 A、实际是 B"的状态 |

- **不允许**批量 `Set` 的事务语义（无 `BeginTransaction`）。多键修改由调用方逐条 `Set`；
  若需原子应用（如"切换主题"要改 5 个键），由**调用方**使用配置文档定义的"主题预设"机制（一个键 `appearance.preset`）。
- `Set` 必须在 **100 ms** 内返回（应用动作可以异步，但返回值必须表示"已接受"）。
- 危险键（`session.lock_on_suspend`、`privacy.telemetry`、`update.channel`）要求 `token`（见 0.5）。

### 3.4 信号 `Changed(s schema, s key, v value)`

| 项 | 内容 |
|---|---|
| 签名 | `ssv`（三个参数：`schema`、`key`、`value`） |
| 语义 | 某个键的值已改变并已应用 |
| `schema` | schema 名，当前固定为 `os.ming.settings`（为未来拆分预留；客户端应忽略其具体值，只按 `key` 分支） |
| 触发时机 | `Set` 成功应用后；外部编辑文件后由 inotify 检测到并重新加载后；迁移/默认值补齐导致实际值变化后 |
| 不触发 | `Set` 相同值；只读键的读取；文件被写入但值未变 |
| 保证 | 同一键的 `Changed` 严格有序（按调用顺序）；不同键无顺序保证 |
| 初始状态 | **不**提供 `Changed` 的全量快照；客户端启动时必须先 `List` + `Get` 建快照，再订阅 `Changed` |

- 客户端必须容忍"收到 `Changed` 但值与自己已知的相同"（去抖后仍可能重复）。
- 客户端必须容忍在订阅前发生的变更（因此需要"先读后订阅"，并接受极小的竞态窗口；
  对关键键（`appearance.preset`、`care.enabled`）要求客户端在收到 `Changed` 后重新 `Get` 一次确认）。

---

## 4. `os.ming.Store1`

- 总线名：`os.ming.Store`；路径：`/os/ming/Store`
- 提供者：`ming-store`（应用商店后端）
- 消费者：`ming-store` UI、`ming-shell`（启动器搜索里带出商店结果）、OOBE（推荐应用）
- 网络失败、签名失败、磁盘不足是常态路径，**必须**都有明确错误码，不允许"转圈到底"

### 4.1 `Search(s q) → a(ssss)`

| 项 | 内容 |
|---|---|
| 签名 | `s` → `a(ssss)`，每项 `(id, name, version, summary)` |
| 语义 | 搜索应用（本地索引优先，必要时联网） |
| 幂等性 | **I-0** |
| 错误 | `os.ming.Error.InvalidArgument`（`q` 为空或长度 > 128）<br>`os.ming.Error.Unavailable`（本地索引未就绪）<br>`os.ming.Error.Failed` |
| 超时 | 本地 200 ms，联网 5 s；超时返回**本地结果**并附带 `data` 说明"未联网"（不返回错误） |
| 排序 | 精确匹配 > 前缀匹配 > 模糊匹配；同分按安装量降序；最多返回 100 条 |
| 降级 | 无网络 → 只用本地索引；本地索引损坏 → 返回 `Unavailable`，UI 显示"应用库暂时不可用，请稍后重试" |

- `id` 是反向域名（`os.ming.app.files`）或 Flatpak app id（`org.gnome.Calculator`），全局唯一且稳定。
- `name`/`summary` 必须已本地化到当前语言（`LANG`），无本地化时回退英文。
- `version` 为展示用字符串（可含 `~`），不做语义比较。

### 4.2 `Install(s id) → ()`

| 项 | 内容 |
|---|---|
| 签名 | `s` → `""` |
| 语义 | 开始安装；**立即返回**，进度通过 `Progress` 信号报告 |
| 幂等性 | **I-3**（事务型）：同一 `id` 已在安装中 → `Busy`；已安装 → `Conflict`（UI 显示"已安装"而不是报错） |
| 前置条件 | 有效 `token`；磁盘可用空间 ≥ 包大小 × 2.5 |
| 错误 | `NotFound`、`Busy`、`Conflict`、`NotAuthorized`、`InvalidArgument`（id 格式非法）<br>`os.ming.Error.Failed`（下载/校验/安装失败，`data` 带详情）<br>`os.ming.Error.NotSupported`（架构不匹配） |
| 副作用 | 创建事务记录（`~/.local/state/ming/store/transactions.jsonl`）；`Progress` 信号流；结束时发 `Progress(id, 100.0, "done")` 或 `Progress(id, pct, "failed")` |
| 取消 | 通过 `Remove(id)`？**否**。取消通过 `Cancel(id)`（见 4.4） |

- 安装流程阶段（`Progress.state` 取值，冻结）：`queued` → `downloading` → `verifying` → `installing` → `configuring` → `done` | `failed` | `cancelled`
- `Progress.pct` 是 **0.0–100.0** 的 `d`；阶段内单调不减（跨阶段可回退，例如 `downloading 100 → verifying 0`，
  客户端必须用 `state` 判断而不是假设全局单调）。
- 权限：系统级安装（写 `/usr`）走 polkit；用户级安装（Flatpak `--user`）不需要。
- 失败必须**清理**（不留半装状态），并在 `data` 中给出可读原因（网络/空间/签名/依赖）。

### 4.3 `Remove(s id) → ()`

| 项 | 内容 |
|---|---|
| 签名 | `s` → `""` |
| 语义 | 卸载应用；立即返回，进度通过 `Progress` 报告（`state = "removing"`） |
| 幂等性 | **I-3** |
| 前置条件 | 有效 `token`；应用未在运行（若在运行 → `Busy`，UI 提示"请先关闭该应用"） |
| 错误 | `NotFound`、`Busy`、`NotAuthorized`、`Failed` |
| 额外 | 卸载系统关键应用（`os.ming.app.files`、`os.ming.app.settings`、`os.ming.app.store`）→ `NotSupported` |
| 副作用 | 卸载后保留用户数据（除非调用方另调 `PurgeData(id)`，v1 不提供，改为在 UI 里勾选"同时删除个人数据"→ 由 UI 调两次） |

### 4.4 `Cancel(s id) → ()`（补充，冻结）

| 项 | 内容 |
|---|---|
| 签名 | `s` → `""` |
| 语义 | 取消进行中的安装/卸载 |
| 幂等性 | **I-1**：无进行中事务 → 无操作（不报错） |
| 错误 | `Failed`（取消失败，事务已进入不可中断阶段如 `configuring`） |
| 副作用 | 清理下载缓存与临时目录；发 `Progress(id, pct, "cancelled")` |

### 4.5 信号 `Progress(s id, d pct, s state)`

| 项 | 内容 |
|---|---|
| 签名 | `sds`（三个参数：`id`、`pct`、`state`） |
| 语义 | 某个应用事务的进度 |
| 频率 | ≤ 10 Hz（下载阶段按 100 ms 节流；`pct` 变化 < 0.5% 不发） |
| 终态 | 必须发一次且仅一次 `state ∈ {done, failed, cancelled}`，之后不再发该 `id` 的信号 |
| 保证 | 同一 `id` 的信号严格有序；不同 `id` 可交错 |
| 客户端义务 | 收到终态后必须停止显示进度；不得依赖 `pct == 100.0` 判断成功（用 `state`） |

---

## 5. `os.ming.Update1`（OTA，本轮重点）

### 5.0 部署形态

- **总线名**：`os.ming.Update`。由 `ming-updated` 提供。
- **服务位置**：`ming-updated` 是**系统服务**（`systemd` system unit，`User=ming-updater`），因为它要写 A/B 槽位。
  但为了让无特权的 UI 直接调用，`ming-updated` 在**会话总线**上注册同名接口，作为到系统服务的**代理**：
  - `ming-updated`（system）监听 `/run/ming/update.sock`（Unix socket，`0660`，组 `ming-update`）；
  - 会话侧的 `ming-shell` 内置一个轻量代理，把 `os.ming.Update1` 调用转发到该 socket，并把返回/信号原样回传；
  - 授权：socket 上的 `SO_PEERCRED` 校验 UID 属于活动会话，且调用方 PID 在 `ming-session` 的允许集合内。
- **为什么不在系统总线上直接暴露**：系统总线的 D-Bus 策略配置在不同发行版上不一致，且 polkit 交互在 greeter 阶段不可用；
  Unix socket + peer cred 更可控，且便于在 live/installer 环境降级。
- **唯一真相**：`/etc/ming-update/state.json`（root:root, 0644），由 `ming-updated` 原子写。
  D-Bus 只是它的视图。

### 5.1 状态机（冻结）

```
                    ┌──────────────────────────────────────────────┐
                    │                                              │
   ┌────────┐  Check()   ┌──────────┐  有更新   ┌───────────┐     │
   │  idle  │───────────>│ checking │──────────>│ available │     │
   └────────┘            └──────────┘           └───────────┘     │
        ▲                     │ 无更新/出错            │ Start()   │
        │                     ▼                       ▼           │
        │                ┌────────┐            ┌────────────┐     │
        └────────────────│  done  │            │ downloading│     │
                         └────────┘            └────────────┘     │
                              ▲                       │ 完成       │
                              │                       ▼           │
                         ┌──────────┐          ┌────────────┐     │
                         │post-boot-│          │ verifying  │     │
                         │  check   │          └────────────┘     │
                         └──────────┘                 │ 通过       │
                              ▲                       ▼           │
                              │                ┌────────────┐     │
                         ┌──────────┐          │  staging   │     │
                         │rebooting │<─────────└────────────┘     │
                         └──────────┘                 │ 完成       │
                              │                       ▼           │
                              │                ┌────────────┐     │
                              │                │   ready    │     │
                              │                └────────────┘     │
                              │                       │ 用户确认重启 │
                              │                       ▼           │
                              │                 (rebooting)       │
                              │                                   │
                              └────────── 任意状态 ────────────────┘
                                       失败 → failed
                                       启动自检失败 → rolled_back
```

**状态定义（`State().state` 的全部取值，冻结，不得增删）**：

| 状态 | 语义 | 允许的转移 | 是否可 `Cancel` |
|---|---|---|---|
| `idle` | 空闲，无进行中的更新 | → `checking`（`Check`） | 否 |
| `checking` | 正在查询更新源、校验签名清单 | → `available` / `idle`（无更新）/ `failed` | 是（→ `idle`） |
| `available` | 有新版本，等待用户确认下载 | → `downloading`（`Start`）/ `idle`（`Cancel`） | 是（→ `idle`） |
| `downloading` | 正在下载镜像/包 | → `verifying` / `failed` / `idle`（`Cancel`） | 是（→ `idle`） |
| `verifying` | 校验 SHA256 + Minisign 签名 | → `staging` / `failed` | 是（→ `idle`，仅在前 2 s） |
| `staging` | 写入非活动 A/B 槽位 | → `ready` / `failed` | **否**（写槽位不可中断） |
| `ready` | 已就绪，等待重启 | → `rebooting` / `idle`（用户放弃，需 `Cancel` 清理 staging） | 是（→ `idle`，清理槽位） |
| `rebooting` | 即将重启进入新槽位（已写入 GRUB 一次性条目） | → `post-boot-check`（重启后） / `failed`（重启失败） | **否** |
| `post-boot-check` | 新槽位启动后的健康检查 | → `done` / `rolled_back` | **否** |
| `done` | 更新成功完成 | → `idle`（下一次 `Check`） | 否 |
| `failed` | 失败（下载/校验/写盘/重启） | → `idle`（`Cancel`/重试） | 是（→ `idle`） |
| `rolled_back` | 新槽位自检失败，已回滚到旧槽位 | → `idle` | 是（→ `idle`） |

**硬性规则**：

1. **状态只能沿上图转移**。任何未列出的转移请求返回 `os.ming.Error.Conflict`（`data` 说明当前状态与目标状态）。
2. 状态变更必须先**原子写** `state.json`（temp + rename + fsync），**再**发 `StateChanged` 信号。
   崩溃后重启 `ming-updated` 必须从 `state.json` 恢复，且恢复后的状态必须与最后一次成功写入的一致。
3. `rebooting` 与 `post-boot-check` 跨越重启：重启前写 `state.json` 的 `pending_slot` 与 `boot_id`；
   启动后 `ming-updated` 比对 `/proc/sys/kernel/random/boot_id`，若与记录不同且 `pending_slot` 是当前槽位 → 进入 `post-boot-check`。
4. `post-boot-check` 失败（版本号不符、`/home` 未挂载、关键服务未起来、GRUB 保存条目回读失败）→
   **自动**回滚：写 GRUB 一次性条目指向旧槽位 → `rolled_back`。**不询问用户**（此时可能已经没有可用 UI）。
5. `rolled_back` 之后必须**保留**旧槽位可用，并让用户看到一次通知："更新未能完成，已恢复到之前的版本"。
6. `Cancel` 在 `staging` / `rebooting` / `post-boot-check` 返回 `os.ming.Error.Busy`，**不**中断（中断会留半写槽位）。

### 5.2 `Check() → ()`

| 项 | 内容 |
|---|---|
| 签名 | `""` → `""` |
| 语义 | 异步检查更新；结果通过 `StateChanged` 报告（`idle → checking → available/idle`） |
| 幂等性 | **I-3**：`checking` 中重复调用 → `Busy` |
| 前置条件 | `state ∈ {idle, done, failed, rolled_back}`；网络可用（无网络不算错误，见下） |
| 错误 | `os.ming.Error.Busy`（正在检查/下载/暂存）<br>`os.ming.Error.Conflict`（状态不允许）<br>`os.ming.Error.Failed`（更新源返回非法清单 / 签名无效） |
| 副作用 | 写 `state.json`；网络请求（TLS 1.2+，Minisign 校验）；成功后 `available` 携带 `target_version` |
| 超时 | 15 s；超时 → `failed`，`reason = "network-timeout"` |
| 降级 | 无网络 → `idle`，`reason = "no-network"`（**不是** `failed`：离线是正常状态，不应在 UI 上显示红色错误）<br>更新源签名无效 → `failed`，`reason = "signature-invalid"`（**必须**显示为安全问题，不允许静默忽略） |

- 自动检查：`ming-updated` 每 6 小时（±10% 抖动）检查一次；开机后 90 s 内不检查（避免与启动竞争 I/O）。
- `Check()` 不得在 `ready` 状态下被调用（`Conflict`）——已有待安装更新时不该再查。

### 5.3 `Start() → ()`

| 项 | 内容 |
|---|---|
| 签名 | `""` → `""` |
| 语义 | 开始下载并暂存更新；立即返回，进度通过 `Progress` |
| 幂等性 | **I-3** |
| 前置条件 | `state == available`；有效 `token`；磁盘可用空间 ≥ 镜像 × 2 + 512 MB；电量 > 20%（笔记本） |
| 错误 | `Conflict`（状态不对）<br>`NotAuthorized`（无 token）<br>`os.ming.Error.Failed`（空间不足 / 电量过低 / 无法写槽位）<br>`Busy` |
| 副作用 | `available → downloading → verifying → staging → ready`；`Progress` 全程报告 |
| 断电保护 | 每个阶段结束写 `state.json`；`downloading` 支持**断点续传**（按已下载字节数 + 分片哈希）；`staging` 不可续，中断后需从 `downloading` 重来 |

- `Progress.phase` 与状态对应：`downloading` / `verifying` / `staging`；`detail` 是本地化短句（"正在下载 3/8"）。
- 下载必须支持限速与"暂停"？v1 **不提供**暂停（减少状态组合）；只提供 `Cancel`。
- 在 2 GB 机器上必须使用流式校验（边下边算 SHA256），不得把整个镜像读进内存。

### 5.4 `Cancel() → ()`

| 项 | 内容 |
|---|---|
| 签名 | `""` → `""` |
| 语义 | 取消当前更新流程并清理临时产物 |
| 幂等性 | **I-1**：无可取消状态时无操作（不报错） |
| 错误 | `os.ming.Error.Busy`（`staging`/`rebooting`/`post-boot-check`，不可中断）<br>`os.ming.Error.Failed`（清理失败，`data` 说明残留路径） |
| 副作用 | 删除下载缓存与暂存目录；`ready` 状态下还需删除已写入的槽位内容（**保留**槽位分区本身）；状态 → `idle` |
| 保证 | 取消后必须回到 `idle` 且 `state.json` 中不残留 `pending_slot` |

### 5.5 `Rollback() → ()`

| 项 | 内容 |
|---|---|
| 签名 | `""` → `""` |
| 语义 | 手动回滚到上一个已知良好槽位（用户主动"退回到之前的版本"） |
| 幂等性 | **I-3** |
| 前置条件 | `state ∈ {done, failed}` **且** `state.json` 中有 `previous_slot` 且该槽位通过完整性校验；有效 `token`；`CanRollback()` 为真 |
| 错误 | `os.ming.Error.NotSupported`（无 A/B 布局 / 无可用上一槽位 / 单槽安装）<br>`os.ming.Error.Conflict`（状态不允许，如 `downloading`）<br>`NotAuthorized`<br>`os.ming.Error.Failed`（上一槽位校验失败） |
| 副作用 | 写 GRUB 一次性条目指向 `previous_slot` → 状态 → `rebooting` → 重启后 `post-boot-check`（对旧版本同样执行健康检查）→ `done`（或 `failed` 若旧版本也起不来） |
| 降级 | 无 A/B 布局的机器 → `NotSupported`，UI 隐藏该入口（**不得**显示一个点了会失败的按钮） |

- `Rollback()` 与"自动回滚"（`post-boot-check` 失败）共用同一实现，区别只是触发者与是否需要 token。
- 回滚不得删除新版本槽位的内容（用户可能想再切回去）。

### 5.6 `State() → (s state, s reason, d progress, s version)`

| 项 | 内容 |
|---|---|
| 签名 | `""` → `ssds`：`state`（状态机值）、`reason`（机器可读原因，`idle` 时为 `""`）、`progress`（0.0–100.0，非进行中时为 0.0）、`version`（目标版本或当前版本） |
| 语义 | 同步读取当前更新状态（用于 UI 首次打开、以及收到 `StateChanged` 后补全细节） |
| 幂等性 | **I-0** |
| 错误 | `os.ming.Error.Unavailable`（`ming-updated` 未运行）<br>`os.ming.Error.Failed`（`state.json` 损坏） |
| 时延 | ≤ 20 ms（读内存缓存，不读盘） |
| 降级 | `state.json` 损坏 → 返回 `idle` + `reason = "state-corrupt"`，并触发一次自动修复（备份损坏文件为 `state.json.bad`） |

**`reason` 取值（冻结，机器可读，UI 负责本地化）**：

| `reason` | 含义 | UI 处理 |
|---|---|---|
| `""` | 无特殊原因 | 无 |
| `no-network` | 离线 | 中性提示 |
| `network-timeout` | 请求超时 | 可重试 |
| `no-update` | 已是最新 | 绿色"已是最新版本" |
| `signature-invalid` | 签名校验失败 | **红色安全警告**，建议联系支持 |
| `checksum-mismatch` | 分片/整包哈希不符 | 可重试 |
| `insufficient-space` | 空间不足 | 显示所需/可用空间 |
| `low-battery` | 电量过低 | 提示插电 |
| `slot-write-failed` | 写槽位失败 | 可重试；连续两次则隐藏入口 |
| `health-check-failed` | 新槽位自检失败 | 说明已回滚 |
| `reboot-failed` | 重启后未进入新槽位 | 说明已回滚 |
| `state-corrupt` | 状态文件损坏 | 中性提示 |
| `cancelled` | 用户取消 | 无提示 |
| `unsupported-layout` | 单槽安装，不支持回滚 | 隐藏回滚入口 |

### 5.7 信号

#### `Progress(d pct, s phase, s detail)`

| 项 | 内容 |
|---|---|
| 签名 | `d s s` |
| `pct` | 0.0–100.0；**当前阶段内**单调不减 |
| `phase` | `downloading` / `verifying` / `staging` / `rebooting`（与状态机一致） |
| `detail` | 面向用户的本地化短句（≤ 30 字），如"正在下载（第 3 个，共 8 个）" |
| 频率 | ≤ 4 Hz（2 GB 机器上避免 UI 重绘开销）；`pct` 变化 < 1% 不发 |
| 边界 | 只在 `downloading`/`verifying`/`staging`/`rebooting` 期间发；其他状态不发 |

#### `StateChanged(s state, s reason)`

| 项 | 内容 |
|---|---|
| 签名 | `ss`（两个参数：`state`、`reason`） |
| 触发 | 每次状态转移后**一次**，且必须在 `state.json` 落盘之后 |
| 保证 | 严格有序；客户端可用它做 UI 主状态机 |
| 不触发 | 同一状态内的进度变化（走 `Progress`） |
| 客户端义务 | 收到后应调用 `State()` 补全 `progress`/`version`（信号不带这些字段，避免大消息） |

### 5.8 跨重启的持久化字段（`/etc/ming-update/state.json`）

| 字段 | 类型 | 说明 |
|---|---|---|
| `state` | string | 状态机值 |
| `reason` | string | 见 5.6 表 |
| `target_version` | string | 目标版本 |
| `current_version` | string | 当前运行版本 |
| `pending_slot` | string | `"A"` / `"B"` / `""` |
| `active_slot` | string | `"A"` / `"B"` / `"single"` |
| `previous_slot` | string | 上一个已知良好槽位 |
| `boot_id` | string | 写入时的 `/proc/sys/kernel/random/boot_id` |
| `progress` | double | 最后已知进度 |
| `phase` | string | 最后已知阶段 |
| `updated_at` | int64 | Unix 时间戳 |
| `manifest_sha256` | string | 已验证清单的哈希（审计用） |

- 文件权限 `0644`，`root:root`；写入必须原子（`O_TMPFILE` + `rename` + `fsync` 目录）。
- 任何字段缺失时按 `idle` 处理，并记 warning；不得因为字段缺失而崩溃。

---

## 6. `org.freedesktop.Notifications`（由 `ming-shell` 实现）

- 总线名：`org.freedesktop.Notifications`；路径：`/org/freedesktop/Notifications`
- 提供者：`ming-shell`（通知守护内嵌在 SHELL 中，不单独起进程——省一个 GTK 进程约 25 MB RSS，对 2 GB 地板有意义）
- 规范版本：Desktop Notifications Specification 1.2

### 6.1 必须实现的方法

| 方法 | 签名 | 要求 |
|---|---|---|
| `GetCapabilities()` | `"" → as` | 必须返回（至少）：`body`、`body-markup`、`body-hyperlinks`、`icon-static`、`actions`、`persistence`、`sound`。**不得**返回 `icon-multi`（v1 不支持多图标） |
| `Notify(app_name, replaces_id, app_icon, summary, body, actions, hints, expire_timeout)` | `susssasa{sv}i → u` | 见 6.2 |
| `CloseNotification(id)` | `u → ""` | 关闭指定通知；不存在时**静默成功**（规范要求，不报错） |
| `GetServerInformation()` | `"" → ssss` | 返回 `("ming-shell", "Ming OS", "26.5.0", "1.2")` |

### 6.2 `Notify` 行为细则（冻结）

**参数处理**：

| 参数 | 要求 |
|---|---|
| `app_name` | 为空时用 `_NET_WM_PID`/`WM_CLASS` 反查应用名；仍失败则显示"系统" |
| `replaces_id` | `0` = 新通知；非 0 且存在 → **原地更新**（同一 `id`，不新起一个，不重播入场动画，重置超时计时）；非 0 但不存在 → 当新通知处理，返回新 `id` |
| `app_icon` | 支持图标名（XDG icon theme）与绝对路径 PNG；**拒绝** SVG 之外的远程 URL（安全）；无法加载 → 用应用图标 |
| `summary` | 必填；为空时整条通知被丢弃并返回 `id = 0`（规范允许） |
| `body` | 支持 `body-markup`（Pango markup 子集）；必须做**标签白名单**（`b/i/u/a/span`），剥离 `<script>` 等；超 2000 字节截断 |
| `actions` | 交替的 `(id, label)` 字符串数组；最多渲染 **2 个**按钮（更多进"更多"菜单）；`default` 动作必须支持（点击通知本体触发） |
| `hints` | 见 6.3 |
| `expire_timeout` | `-1` = 用服务器默认（5000 ms）；`0` = 永不超时（仅当 `urgency=critical` 时允许，否则按 5000 ms）；正数 = 毫秒，上限 60000 |

**服务器行为**：

- 通知以 `_NET_WM_WINDOW_TYPE_NOTIFICATION` 窗口绘制，右上角堆叠，最多 **4 条**可见，更多进队列。
- 关闭时发 `NotificationClosed(id, reason)`，`reason`：`1` 超时、`2` 用户关闭、`3` 调 `CloseNotification`、`4` 被替换。
- 动作点击发 `ActionInvoked(id, action_id)`，随后发 `NotificationClosed(id, 2)`。
- **不得**因为通知而改变焦点、`_NET_ACTIVE_WINDOW` 或工作区。
- 通知队列在内存中最多保留 50 条（超出丢最旧的）；通知历史持久化到 `~/.local/state/ming/notifications.jsonl`（上限 200 条，
  由 `Settings1` 的 `notifications.history_size` 控制）。

### 6.3 必须支持的 hints

| hint | 类型 | 行为 |
|---|---|---|
| `urgency` | `y`（0=low, 1=normal, 2=critical） | `critical` 永不自动超时、不静默、显示在队列顶部；`low` 不发声 |
| `category` | `s` | 用于 DND 分类过滤（`device`、`email`、`im`、`transfer` 等） |
| `desktop-entry` | `s` | 用于反查应用图标/名称（优先于 `app_icon`） |
| `image-data` / `image_data` | `(iiibiiay)` | 内联图像（`width, height, rowstride, has_alpha, bits_per_sample, channels, data`）；限制 ≤ 256×256、≤ 512 KB，超出忽略 |
| `icon_data` | `(iiibiiay)` | 同上（`icon_data` 是旧拼写，两者都必须接受） |
| `sound-name` | `s` | freedesktop sound theme 名；音量跟随 `sound.effects_volume` |
| `sound-file` | `s` | 绝对路径 WAV/OGG；**只允许** `$XDG_DATA_DIRS` 与 `~/.local/share/sounds` 下的文件 |
| `suppress-sound` | `b` | 为真时不发声 |
| `transient` | `b` | 为真时不进历史、不堆叠（同一 `replaces_id` 原位更新） |
| `resident` | `b` | 为真时关闭按钮不销毁，仅隐藏（用于常驻类通知） |
| `x` / `y` | `i` | **忽略**（通知位置由 SHELL 决定；允许应用建议位置会让 UI 不可预测） |
| `action-icons` | `b` | 忽略（v1 不支持图标按钮） |
| `X-Ming-Priority` | `s` | `os.ming` 扩展：`background`/`normal`/`foreground`，覆盖 `urgency` 的排序 |
| `X-Ming-Actions` | `as` | `os.ming` 扩展：`["action-id:标签", ...]`，便于自研应用免去拼接 `actions` 数组 |
| `X-Ming-CareMode-Text` | `s` | 关怀模式下的替换文案（更长、更直白） |

- 未知 hint **必须忽略**，不得报错（规范要求）。
- `body-markup` 能力已声明时，客户端可能发 HTML 实体；必须正确解码且**不**做 XSS 式执行（Pango 无脚本，但仍需剥离 `<a href="javascript:">`）。

### 6.4 与 DND / 全屏 / 锁屏的交互

| 场景 | 行为 |
|---|---|
| 免打扰（DND）开启 | 通知**不**显示，进历史；`critical` 仍显示（安全例外） |
| 全屏窗口 | 不显示像素，进队列；退出全屏后**不**补弹（避免"迟到的通知"）；`critical` 例外（显示 3 s 后自动消失） |
| 锁屏 | 不显示（隐私）；`critical` 也不显示（锁屏后无人看得到，显示反而泄露内容） |
| 关怀模式 | 字号 ×1.25、停留时间 ×1.6、按钮更大（见配置文档） |
| 应用退出 | 其通知在 60 s 后自动清除（避免残留"幽灵通知"） |

---

## 7. 锁屏与休眠对接

### 7.1 `org.freedesktop.ScreenSaver`

- 总线名：`org.freedesktop.ScreenSaver`；路径：`/org/freedesktop/ScreenSaver`，并在 `/ScreenSaver` 注册**同一对象**的别名
  （老客户端只用后者，两处都必须可用）
- 提供者：`ming-shell`（转发给 `ming-lock`）

| 方法 | 签名 | 语义 | 幂等性 | 错误 |
|---|---|---|---|---|
| `Lock()` | `"" → b` | 锁定屏幕；返回 `true` 表示已受理 | **I-0** | 无（失败返回 `false`） |
| `GetActive()` | `"" → b` | 当前是否已锁屏 | **I-0** | 无 |
| `Inhibit(app_name, reason)` | `ss → u` | 抑制锁屏/黑屏（如看视频）；返回 cookie | **I-2** | `os.ming.Error.InvalidArgument`（空 app_name） |
| `UnInhibit(cookie)` | `u → ""` | 释放抑制 | **I-1** | 无（未知 cookie 静默成功） |
| `SimulateUserActivity()` | `"" → ""` | 模拟用户活动（重置空闲计时） | **I-1** | 无 |

- 信号：`ActiveChanged(b)` 在锁屏状态变化时发出。
- 抑制必须**有上限**：单个 inhibitor 最长 4 小时，超时自动释放并记日志（防止"某应用抑制了锁屏，用户离开后机器一直不锁"）。
- 抑制期间 `Lock()` **仍然生效**（用户显式锁屏优先于应用抑制）。
- 会话结束时清理所有 inhibitor。

### 7.2 `org.freedesktop.login1`（只读/受限对接）

**会话侧（`/org/freedesktop/login1/session/self`）**：

| 成员 | 方向 | 用途 |
|---|---|---|
| `Lock()` | 调用 | `Session1.Lock()` 的最终回退路径（见 2.1） |
| `SetLockedHint(b)` | 调用 | 锁屏成功/解除时同步给 logind，使 `loginctl` 与系统状态一致 |
| `Terminate()` | 调用 | 注销的最终回退（`Session1.Logout()` 内部使用） |
| `Lock` 信号 | 订阅 | 外部（如 `loginctl lock-session`、合盖、电源键）要求锁屏 → `ming-shell` 必须响应 |
| `Unlock` 信号 | 订阅 | 一般不用（解锁只能由用户在本机完成） |

**管理器侧（`/org/freedesktop/login1`）**：

| 成员 | 方向 | 用途 |
|---|---|---|
| `CanSuspend()` / `CanHibernate()` / `CanPowerOff()` / `CanReboot()` | 调用 | 决定 UI 上按钮是否可用（返回 `"yes"`/`"no"`/`"challenge"`/`"na"`） |
| `Suspend(b)` / `Hibernate(b)` / `PowerOff(b)` / `Reboot(b)` | 调用 | 实际动作（`interactive=false`，因为已由 UI 确认） |
| `PrepareForSleep(b)` | 订阅 | `true` = 即将睡眠（清 ping 计时、写会话状态）；`false` = 已唤醒（重算拓扑、重置计时、刷新通知） |
| `Inhibit(what, who, why, mode)` | 调用 | 更新/安装期间抑制关机（`what="shutdown:sleep"`，`mode="block"`）；必须配对 `Inhibit` fd 关闭 |

**合盖/电源键**：

- 由 `logind` 的 `HandleLidSwitch=` 配置决定；本项目在镜像里设 `HandleLidSwitch=suspend`、`HandleLidSwitchDocked=ignore`。
- `ming-settings` 的 `power.lid_action` 通过写 `/etc/systemd/logind.conf.d/90-ming.conf` 生效（需 root，走 polkit），
  而不是在会话层拦截——拦截会与 logind 的默认行为竞争。

**电源键**：`logind` 的 `HandlePowerKey=poweroff` 会被本项目改为 `HandlePowerKey=ignore`，
由 `ming-session` 监听 ACPI 事件并调用 `os.ming.Shell1` 显示**确认对话框**（小白不能误触直接关机）。

### 7.3 锁屏与休眠的时序（必须遵守）

```
Suspend() 被调用
  ├─> 1. 检查 login1.CanSuspend()      → "no" → NotSupported
  ├─> 2. 检查 Update1.State()          → staging/rebooting → Busy
  ├─> 3. （若 session.lock_on_suspend）Lock()
  ├─> 4. 通知 ming-wm 清 ping 计时器
  ├─> 5. 写 session.json（会话恢复数据）
  ├─> 6. login1.Manager.Suspend(false)
  └─> 7. 收到 PrepareForSleep(false) → 重算显示器 → 重置 ping → 刷新通知 → 恢复锁屏层
```

- 步骤 3 失败（锁屏起不来）→ **中止休眠**（返回 `Failed`）。理由：带着未锁的屏幕休眠会泄露内容。
- 步骤 6 被 inhibitor 阻止 → 返回 `Busy` 并说明"有程序正在阻止休眠"（列出 inhibitor 的应用名）。

---

## 8. 接口自检清单（实现方准入）

每个服务在 CI 中必须通过：

| 检查项 | 要求 |
|---|---|
| 内省 | `gdbus introspect --session --dest <name> --object-path <path>` 成功，且签名与本文档逐字一致 |
| 错误名 | 所有失败路径返回本文档列出的错误名；未列出的错误名视为失败 |
| 错误消息 | `message` 长度 ≤ 40 字符，不含英文技术词（`data` 里才可以有） |
| 幂等 | 每个标 `I-0` 的方法重复调用 100 次，状态与信号数不变 |
| 并发 | 同一方法从 8 个连接并发调用，无崩溃、无死锁（10 s 内全部返回） |
| 属性 | `Version`/`Ready`/`Owner` 存在且类型正确 |
| 信号 | 信号签名与文档一致；`StateChanged`/`Changed`/`Progress` 的顺序保证被测试覆盖 |
| 降级 | 依赖服务被杀掉后，方法在 5 s 内返回 `Unavailable`/`Failed`，**不**挂起 |

---

## 9. 附：与 EWMH 文档的对应关系

| 本文件接口 | 影响的 X11 属性（由 `ming-wm` 落笔） |
|---|---|
| `Shell1.ShowDesktop()` | `_NET_SHOWING_DESKTOP` |
| `Shell1.SetDockVisible()` | `_NET_WM_STRUT_PARTIAL`（SHELL 自己写）→ `_NET_WORKAREA`（WM 写） |
| `Shell1._FullscreenCountChanged()` | `_NET_WM_STATE_FULLSCREEN` 的 dock 隐藏副作用 |
| `Session1.Lock()` | 无（锁屏是 override-redirect 层） |
| `Session1.RestartComponent("wm")` | `_NET_SUPPORTING_WM_CHECK` 重建、全部 root 属性重建 |
| `Settings1.Set("workspaces.count")` | `_NET_NUMBER_OF_DESKTOPS`、`_NET_DESKTOP_NAMES`、`_NET_WORKAREA` |
| `Settings1.Set("workspaces.names")` | `_NET_DESKTOP_NAMES` |
| `Update1.Start()` | 无 |
| `Notifications.Notify()` | 创建 `_NET_WM_WINDOW_TYPE_NOTIFICATION` 窗口 |

---

**冻结声明**：本文件为冻结契约。新增方法/信号、修改签名或错误码、调整状态机转移，必须提交提案并经签署。
实现方不得以"更方便"为由增加隐式行为；客户端不得依赖未文档化的实现细节。
