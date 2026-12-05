# Ming Desktop 1.0 — EWMH / ICCCM 支持矩阵

> **状态：冻结契约 v1.0（frozen contract）**
> 本文件为「Ming Desktop 1.0」窗口管理层（`ming-wm`）与外壳层（`ming-shell`）的冻结基准。
> 任何对属性语义、写入时机、错误处理的改动**必须走提案**：新增 `docs/design/proposals/YYYY-MM-DD-<slug>.md`，
> 经 PM + `ming-wm` owner + `ming-shell` owner 三方签署后方可修改本文件。
> 违反本文件的实现视为缺陷，而不是"实现差异"。

- 适用版本：Ming OS 26.5.0 Beta / Ming Desktop 1.0
- 协议基线：X11（X.Org 1.21+），EWMH 1.5，ICCCM 2.0
- 工具包：GTK4 + libadwaita（外壳与自研应用）；窗口管理与合成：自研单进程 C11 + xcb
- 硬件地板：2 GB RAM / 老 CPU（无 SSE4.2 假设，软件渲染路径必须可用）
- 相关文件：`ming-desktop-dbus-api.md`、`ming-desktop-config-schema.md`、`ming-desktop-ipc-summary.md`

---

## 0. 本文档的用法与通用约定

### 0.1 角色缩写

| 缩写 | 实体 | 说明 |
|---|---|---|
| **WM** | `ming-wm` | 窗口管理器 + 合成器，**同一进程**，C11 + xcb。EWMH 的权威写入者。 |
| **SHELL** | `ming-shell` | GTK4 外壳：顶栏、dock、启动器、OSD、通知守护。持有 `os.ming.Shell1`。 |
| **CLIENT** | 任意 X11 应用 | 包括 GTK4 自研应用与遗留 X11/Qt/Electron 应用。 |
| **PAGER** | 分页器/任务栏 | 本项目中即 SHELL 的 dock 与启动器，但也必须对第三方 pager 正确。 |
| **SETTINGS** | 设置中心 | `os.ming.Settings1` 消费者。 |
| **TEST** | `tests/test_de_*.py` | pytest 契约测试；每个断言都有稳定 ID。 |

### 0.2 硬性通用规则（违反即缺陷）

1. **原子写入**：所有列表型属性（`ATOM[]`、`CARDINAL[]`）必须**单次** `XChangeProperty(mode=Replace)` 写完。
   禁止 `mode=Append` 增量构建——第三方客户端可能在任意时刻读取，增量写入会产生可观测的撕裂状态。
2. **格式固定**：`format=32` 的属性在 64 位平台上传入的是 `long[]`，**必须显式截断到 32 位**（`(uint32_t)v`）。
   历史上多个 WM 在此处把高 32 位垃圾写进属性，导致 GTK 读到 0x00000000XXXXXXXX 而崩溃。
3. **时间戳来源**：凡语义要求"事件时间戳"的属性（`_NET_ACTIVE_WINDOW`、`_NET_CLOSE_WINDOW`、`WM_TAKE_FOCUS`），
   **只能**使用触发该动作的 X 事件里的 `time` 字段。`CurrentTime`（0）仅在无事件的内部触发时使用，且必须记录为 `0`。
   禁止用 `gettimeofday()` 造时间戳——X 时间戳与墙钟不同源，混用会造成焦点竞争判定完全失效。
4. **XID 生命周期**：只有收到 `DestroyNotify` 才能把窗口从 `_NET_CLIENT_LIST` 移除。
   `UnmapNotify` / `ReparentNotify` 只改变可见性与状态，不代表销毁。
   对已销毁 XID 的所有请求必须吞掉 `BadWindow`/`BadDrawable` 错误（安装 error handler），**绝不 abort 进程**。
5. **属性存在性 ≠ 有效性**：读到的属性长度不符（例如 `_NET_WORKAREA` 不是 `4*N` 个 CARDINAL）时必须回退到默认值并记 debug 日志，
   不得崩溃、不得部分采用。
6. **单显示器退化**：所有多显示器逻辑必须在单显示器（`Xinerama` 单屏 / `RRScreenChangeNotify` 单 CRTC）下产生与 v0 完全相同的几何结果。
   硬件地板机器大量是单屏 1024×768。

### 0.3 测试断言 ID 约定

- `T-<族>-<序号>`：`SUP` 根属性、`STA` 窗口状态、`TYP` 窗口类型、`GEO` 布局几何、`ICC` ICCCM、`PING` 心跳、`FS` 全屏、`MON` 多屏。
- 每条断言必须能在 **Xvfb + 无 GPU** 环境跑通，不得依赖真实显示器。
- 断言取值一律用 `xprop -root <ATOM>` / `xprop -id <XID> <ATOM>` 的原始输出比对，**不比对 WM 内部日志**。
- 参考测试文件：`tests/test_de_ewmh_root.py`、`tests/test_de_ewmh_state.py`、`tests/test_de_ewmh_geometry.py`、
  `tests/test_de_icccm.py`、`tests/test_de_ping.py`、`tests/test_de_fullscreen.py`。

---

## 1. 进程与所有权边界

```
greetd ──spawn──> ming-session (systemd --user 的 target)
                     ├── ming-wm        : 唯一 EWMH 写入者（root 属性、_NET_WM_STATE、_NET_FRAME_EXTENTS）
                     ├── ming-shell     : DOCK/DESKTOP 类型窗口、os.ming.Shell1、通知守护
                     ├── ming-settings  : 后端，读写 settings.json
                     └── 应用进程…       : CLIENT，只写自己的 WM_* / _NET_WM_* 请求
```

- **唯一写入者原则**：SHELL **绝不**直接写 root 上的 `_NET_*` 属性。SHELL 需要改工作区、改激活窗口、改工作区名，
  一律通过 D-Bus → WM 内部 API，由 WM 落笔。这条是硬约束：两个进程同时写 `_NET_CURRENT_DESKTOP` 必然产生竞争，
  且在 2 GB 机器上难以复现、难以排查。
- **例外**：`_NET_WM_STRUT` / `_NET_WM_STRUT_PARTIAL` 由 SHELL 写在自己的 dock 窗口上（这是 EWMH 规定的客户端自述方式），
  WM 读取后合并进 `_NET_WORKAREA`。SHELL 不写 root 的 `_NET_WORKAREA`。
- **`_NET_SUPPORTING_WM_CHECK`** 保证只有 WM 声称自己是 EWMH WM；SHELL 不参与。

---

## 2. 根窗口属性（10 条）

### 2.1 `_NET_SUPPORTED`

- **类型**：`ATOM[]`，root 窗口，`format=32`。
- **语义**：WM 声明自己支持的全部 EWMH hint/属性原子。这是所有 EWMH 客户端做能力探测的唯一入口。
- **写**：WM，在**任何窗口被管理之前**（即 `_NET_SUPPORTING_WM_CHECK` 建立后、首个 `MapRequest` 处理前）一次性写完。
  运行期只在显示器拓扑变化导致能力变化时整体重写。
- **读**：GTK4/GDK、Qt、Electron、Firefox、Java/AWT 在初始化时读一次并缓存到进程生命周期结束。
- **边界**：
  - 列表必须**完整且诚实**：声明了但行为不符（例如声明 `_NET_WM_STATE_SHADED` 却对 CSD 窗口拒绝）比不声明更糟——
    客户端会据此禁用自身的回退路径。因此 `_NET_SUPPORTED` 里出现 `_NET_WM_STATE_SHADED` 是**允许**的
    （SSD 窗口支持），但对 CSD 窗口通过 `_NET_WM_ALLOWED_ACTIONS` 移除 `_NET_WM_ACTION_SHADE`（见 5.7）。
  - 必须包含 `_NET_WM_STATE_*` 全部受支持状态的原子本身，而不仅是 `_NET_WM_STATE` 属性名。
  - 不得包含 `_NET_WM_STATE_*` 之外未实现的实验性原子（如 `_NET_WM_FULLSCREEN_MONITORS` 在 v1 不支持）。
  - 属性必须在 `_NET_SUPPORTING_WM_CHECK` 之后写：某些客户端先查 check 再查 supported。
- **测试断言**：
  - `T-SUP-01`：WM 启动后 500 ms 内，`xprop -root _NET_SUPPORTED` 的原子集合与本文档第 2–5 章声明的集合**逐条相等**（集合比较，快照入库）。
  - `T-SUP-02`：在 WM 已管理 ≥1 个窗口后重启 WM（`ming-wm --replace`），`_NET_SUPPORTED` 内容不变（幂等）。
  - `T-SUP-03`：列表中不含 `_NET_WM_FULLSCREEN_MONITORS`、`_NET_WM_PID` 之外的任何未实现原子；用黑名单断言。
  - `T-SUP-04`：属性写入是单次 `XChangeProperty`（用 xtrace 或 xcb 事件计数断言替换次数 = 1）。

### 2.2 `_NET_CLIENT_LIST`

- **类型**：`WINDOW[]`，root，`format=32`。
- **语义**：WM 管理的全部窗口，按**初始映射顺序**（即窗口首次被 manage 的顺序），**不是**叠放顺序。
- **写**：WM。新窗口 manage 完成、`_NET_FRAME_EXTENTS` 已写后追加；窗口 `DestroyNotify` 后移除。
- **读**：PAGER（dock 的任务项列表）、任务切换器、无障碍工具、`wmctrl -l`。
- **边界**：
  - 必须包含被 iconify 的窗口（这是任务栏能看到最小化窗口的唯一依据）。
  - 必须**排除** override-redirect 窗口、`_NET_WM_WINDOW_TYPE_DOCK/DESKTOP/TOOLTIP` 等本不该出现在任务栏的窗口吗？
    ——**不排除**。EWMH 规定 `_NET_CLIENT_LIST` 含全部 managed 窗口；任务栏过滤是 PAGER 的责任（依据 window type 与 `SKIP_TASKBAR`）。
    这是本契约的明确选择：**WM 不做展示层过滤**，避免同一窗口在不同 pager 里时有时无。
  - 顺序不得随激活/叠放变化而重排（否则 PAGER 的稳定排序被打乱）。叠放用 `_NET_CLIENT_LIST_STACKING`。
  - 窗口从列表移除必须与 `DestroyNotify` 同一事件循环轮次完成，不能延迟到下一个超时周期。
- **测试断言**：
  - `T-SUP-05`：启动 3 个窗口（A、B、C），`_NET_CLIENT_LIST` 顺序严格为 A,B,C。
  - `T-SUP-06`：激活 B、把 A 抬到最上，`_NET_CLIENT_LIST` 顺序仍为 A,B,C（不重排）。
  - `T-SUP-07`：iconify B 后 B 仍在列表中；`_NET_WM_STATE` 含 `HIDDEN`。
  - `T-SUP-08`：销毁 B 后 100 ms 内 B 从列表消失，且长度减 1（无残留）。
  - `T-SUP-09`：dock 自身（`_NET_WM_WINDOW_TYPE_DOCK`）**在**列表中（可被第三方 pager 看到并跳过）。

### 2.3 `_NET_CLIENT_LIST_STACKING`

- **类型**：`WINDOW[]`，root，`format=32`。
- **语义**：同集合，但按**自底向顶**的真实叠放顺序排列（最后一项最上层）。
- **写**：WM。任何导致叠放变化的操作（raise、lower、restack、map、unmap、desktop 切换）后**同轮**更新。
- **读**：PAGER（画任务栏的叠放缩略）、截图/录屏工具（判断遮挡）、`xdotool` 类工具。
- **边界**：
  - 两个列表的**集合必须恒等**（这是最容易出的 bug）；实现上应从同一个内部双向链表派生，禁止两套数据结构。
  - 必须反映真实 X 叠放顺序；建议在每次写入前用 `QueryTree` 校正一次，防止外部 `XRaiseWindow` 造成漂移。
  - dock/顶栏若在独立 layer 上，仍按真实 X 叠放位置出现在此列表（通常靠近顶部），不做特殊处理。
- **测试断言**：
  - `T-SUP-10`：任意时刻 `set(_NET_CLIENT_LIST) == set(_NET_CLIENT_LIST_STACKING)`（属性变化事件驱动，跑 200 次随机操作后仍成立）。
  - `T-SUP-11`：raise A 后，A 是 `_NET_CLIENT_LIST_STACKING` 的最后一项。
  - `T-SUP-12`：切换工作区后，列表集合不变（只变顺序）。

### 2.4 `_NET_ACTIVE_WINDOW`

- **类型**：`WINDOW`，root，`format=32`。无激活窗口时为 `None`（0）。
- **语义**：当前持有输入焦点的顶层窗口。**必须**与真实 `SetInputFocus` 目标一致。
- **写**：WM。焦点变化时立即写；窗口销毁、切到无窗口工作区时写 `None`。
- **读**：PAGER（高亮当前任务）、SHELL 顶栏（显示应用名）、截图工具、自动化测试。
- **边界**：
  - 焦点落在 SHELL 自己的窗口（启动器、OSD）时，`_NET_ACTIVE_WINDOW` **保持**上一个应用窗口不变——
    否则 dock 高亮会在每次按 Win 键时闪断。这是本契约的明确选择。
  - 客户端可通过 ClientMessage 请求激活：`data[0]=timestamp`、`data[1]=source indication`（1=应用，2=pager）。
    应用请求（source=1）必须做**焦点窃取防护**：若 `timestamp` 早于当前焦点窗口最近一次用户交互时间，则拒绝并把窗口
    标记 `DEMANDS_ATTENTION`；pager 请求（source=2）无条件执行。
  - `timestamp == 0`（CurrentTime）的应用请求按"无用户意图"处理：不激活，只标记 attention。
  - 拒绝时**不得**返回错误（ClientMessage 没有回复通道），只写日志。
- **测试断言**：
  - `T-SUP-13`：激活窗口 W 后 `_NET_ACTIVE_WINDOW == W`，且 `XGetInputFocus` 返回 W 或其子窗口。
  - `T-SUP-14`：打开 SHELL 启动器，`_NET_ACTIVE_WINDOW` 不变；关闭启动器后仍不变。
  - `T-SUP-15`：旧时间戳（当前时间 − 5000 ms）的应用激活请求被拒绝，目标窗口获得 `DEMANDS_ATTENTION`，焦点不变。
  - `T-SUP-16`：销毁激活窗口后 100 ms 内 `_NET_ACTIVE_WINDOW` 变为 `0x0` 或下一个合理窗口，**不得**是已销毁 XID。

### 2.5 `_NET_NUMBER_OF_DESKTOPS`

- **类型**：`CARDINAL`，root。
- **语义**：工作区总数，动态可变。
- **写**：WM（SETTINGS 经 `os.ming.Settings1` → WM 内部 API 间接写）。
- **读**：PAGER（画工作区指示器）、`wmctrl -d`。
- **边界**：
  - 取值 **1–9**（本项目策略；超过 9 与 Win+数字快捷键冲突且对小白的认知负担过大）。越界请求被拒绝并保持原值。
  - 增加工作区时**不得**改变现有窗口的 `_NET_WM_DESKTOP` 归属；减少工作区时，被删工作区上的窗口迁移到
    `min(原索引, 新总数-1)`，并**必须**写回 `_NET_WM_DESKTOP`。
  - 减少到 1 时 `_NET_CURRENT_DESKTOP` 归 0。
  - `_NET_DESKTOP_NAMES` 与 `_NET_WORKAREA` 的长度必须同步更新。
- **测试断言**：
  - `T-SUP-17`：设为 4 → `_NET_NUMBER_OF_DESKTOPS == 4`，且 `_NET_WORKAREA` 长度为 16 个 CARDINAL。
  - `T-SUP-18`：4 → 2 且当前在工作区 3（0 基 2）→ 当前变 1，原工作区 3 上的窗口 `_NET_WM_DESKTOP == 1`。
  - `T-SUP-19`：请求 0 或 12 → 拒绝，值不变，返回 D-Bus 错误 `os.ming.Error.InvalidArgument`。

### 2.6 `_NET_CURRENT_DESKTOP`

- **类型**：`CARDINAL`，root，0 基。
- **语义**：当前工作区索引。
- **写**：WM。切工作区、窗口"移动到工作区 N"、工作区数缩减时写。
- **读**：PAGER、SHELL、快捷键系统。
- **边界**：
  - 索引必须 `< _NET_NUMBER_OF_DESKTOPS`；内部统一用 `uint32_t`，禁止负数回绕。
  - 切换必须**原子**完成：先映射新工作区窗口、后取消映射旧工作区窗口，中间不得出现"全屏空白"（视觉闪烁）。
    在软件渲染的 2 GB 机器上，允许最多 1 帧过渡，但不得出现 > 50 ms 的黑屏。
  - 切换后必须重新计算并写入 `_NET_ACTIVE_WINDOW`（新工作区上的焦点窗口；新工作区为空则为 `None`）。
- **测试断言**：
  - `T-SUP-20`：切到工作区 2 后 `_NET_CURRENT_DESKTOP == 2`，且工作区 0 的窗口全部 `IsUnmapped`。
  - `T-SUP-21`：连续切换 20 次（含越界请求），值恒在 `[0, N)`，无 X 错误（`xcb_generic_error_t` 计数为 0）。
  - `T-SUP-22`：切到空工作区后 `_NET_ACTIVE_WINDOW == 0`；切回后有焦点窗口。

### 2.7 `_NET_DESKTOP_NAMES`

- **类型**：`UTF8_STRING[]`，root，**以 `\0` 分隔**（不是 STRING 数组）。
- **语义**：工作区显示名，用于 dock 与顶栏。
- **写**：WM。用户改名（SETTINGS）或工作区数变化时整体重写。
- **读**：PAGER、SHELL。
- **边界**：
  - 元素个数必须**严格等于** `_NET_NUMBER_OF_DESKTOPS`；不等时客户端行为未定义（多数 pager 只显示前 N 个）。
  - 允许空字符串（表示用默认名"工作区 N"），但**不允许**缺少尾随 `\0`。
  - 单个名字长度上限 **64 字节 UTF-8**（截断时必须按 UTF-8 字符边界，不得产生半个码点）。
  - 不得包含控制字符；换行替换为空格。
- **测试断言**：
  - `T-SUP-23`：3 个工作区、名字为"主"、"娱乐"、"工作" → `xprop` 输出中 `\0` 分隔项数 == 3，且 UTF-8 解码无替换字符。
  - `T-SUP-24`：把名字设为 100 个汉字 → 属性值按 UTF-8 边界截断到 ≤64 字节，`g_utf8_validate()` 通过。
  - `T-SUP-25`：工作区数 3 → 5，名字自动补齐为 5 项，补齐项为空字符串。

### 2.8 `_NET_WORKAREA`

- **类型**：`CARDINAL[4*N]`，root，每工作区 `(x, y, width, height)`。
- **语义**：扣除所有 strut 之后的可用桌面矩形，**按工作区**给一份（本项目所有工作区共享同一套 strut，因此 N 份值相同，但仍必须给 N 份）。
- **写**：WM。启动时、strut 变化（dock 显示/隐藏/改尺寸）、显示器拓扑变化、工作区数变化时重算并整体重写。
- **读**：GTK4（用于最大化计算）、Qt、Java/AWT、Electron、`xdotool getdisplaygeometry --shell` 的部分路径。
- **边界**：
  - 必须严格等于"屏幕矩形 − 各边最大 strut"的并集结果；同一边多个 strut 取 **max**，不是求和。
  - 必须按**每个显示器**计算还是按整体？——EWMH 只有全局矩形。本项目策略：`_NET_WORKAREA` 给**主显示器**扣除 strut 后的矩形；
    最大化到副屏时由 WM 内部按副屏矩形减去该屏相交 strut 计算，不写进 `_NET_WORKAREA`。此选择必须记录在 ADR-04（见第 10 章）。
  - 全屏窗口存在时 `_NET_WORKAREA` **不改变**（workarea 描述的是静态可用区，不是当前视口）。
  - 宽度/高度为 0 是非法值；最小强制为 1。
  - strut 导致 workarea 为空（dock 占满全屏，配置错误）时必须回退到整屏并记 warning，不得写 0。
- **测试断言**：
  - `T-SUP-26`：dock 高 64 且贴底 → `_NET_WORKAREA == (0, 0, W, H-64)`。
  - `T-SUP-27`：dock 自动隐藏（不占位）→ `_NET_WORKAREA == (0, 0, W, H)`。
  - `T-SUP-28`：dock 与顶栏同时存在 → workarea 上下各扣一次，且互不重叠。
  - `T-SUP-29`：进入全屏后 `_NET_WORKAREA` 与进入前逐字节相同。
  - `T-SUP-30`：工作区 1→3，`_NET_WORKAREA` 长度 == 12 个 CARDINAL，三份值相同。

### 2.9 `_NET_SHOWING_DESKTOP`

- **类型**：`CARDINAL`，root，0 或 1。
- **语义**：桌面总览模式（"显示桌面"）。1 = 所有普通窗口被隐藏、只留桌面与 dock。
- **写**：WM（由 `os.ming.Shell1.ShowDesktop()` 触发）。
- **读**：PAGER（显示"显示桌面"按钮按下态）、SHELL。
- **边界**：
  - 进入时**不销毁、不 unmap** 客户端窗口（避免应用感知到 `UnmapNotify` 后自行退出或暂停渲染）；
    正确做法是合成器层把窗口透明度降到 0 并停止绘制，同时保持输入区域为空。
    ——这是本契约的明确选择，理由：2 GB 机器上重新 map 一批窗口会触发大量重绘与纹理重建，且部分遗留应用在 unmap 后会丢焦点状态。
  - 进入时 `_NET_ACTIVE_WINDOW` 保持原值（不是 None），退出时恢复原焦点。
  - 幂等：重复 `ShowDesktop()` 不叠加状态；退出用同接口的 `b=false` 语义（见 D-Bus 文档 `ShowDesktop()` 定义为 toggle）。
  - 全屏窗口存在时调用 `ShowDesktop()`：先退出全屏再显示桌面，或拒绝？——**拒绝**并返回 `os.ming.Error.Busy`，
    理由：全屏（视频/演示）用户意图强，静默打断是不可接受的产品行为。
  - 退出时必须恢复进入前的叠放顺序与焦点。
- **测试断言**：
  - `T-SUP-31`：3 个窗口 → ShowDesktop → `_NET_SHOWING_DESKTOP == 1`，3 个窗口仍 `IsViewable` 但合成输出中像素不包含其内容。
  - `T-SUP-32`：再次 ShowDesktop → 值 0，3 个窗口内容恢复，焦点窗口 == 进入前窗口。
  - `T-SUP-33`：有全屏窗口时 ShowDesktop 返回 `os.ming.Error.Busy`，`_NET_SHOWING_DESKTOP` 仍为 0。

### 2.10 `_NET_SUPPORTING_WM_CHECK`

- **类型**：`WINDOW`，root 与一个 WM 自建子窗口**互相指向**。
- **语义**：证明"有一个符合 EWMH 的 WM 正在运行"，并提供 WM 名称。
- **写**：WM。启动时创建隐藏子窗口 `W`，root 的 `_NET_SUPPORTING_WM_CHECK = W`，`W` 自身的同名属性 `= W`，
  `W` 的 `_NET_WM_NAME` = `"Ming WM"`（UTF8_STRING）。
- **读**：所有 EWMH 客户端（`gtk_window_is_composited` 类似探测）、`wmctrl`、`xdotool`。
- **边界**：
  - 该子窗口必须是 **root 的直接子窗口**且**永不映射**（`override_redirect=1`，1×1）。
  - WM 退出时必须销毁 `W` 并删除 root 属性——否则接管的新 WM 与旧值冲突，客户端会读到悬空 XID。
  - `--replace` 场景：新 WM 先销毁旧 check 窗口属性，再建自己的，最后写 root。顺序错会导致短暂"无 WM"窗口期，
    GTK 会在此窗口期禁用 compositing 相关路径。
  - `W` 上除 `_NET_WM_NAME`/`_NET_SUPPORTING_WM_CHECK` 外不写任何属性。
- **测试断言**：
  - `T-SUP-34`：`xprop -root _NET_SUPPORTING_WM_CHECK` 得到 XID，该 XID 上 `_NET_SUPPORTING_WM_CHECK` 值等于自身。
  - `T-SUP-35`：该 XID 的 `_NET_WM_NAME == "Ming WM"`。
  - `T-SUP-36`：`--replace` 重启后新 XID 有效、旧 XID 已销毁（`xwininfo` 报 BadWindow）。
  - `T-SUP-37`：WM 被 SIGKILL 后，新 WM 能在一个干净状态重建 check 窗口（不得因残留属性失败）。

---

## 3. 窗口状态 `_NET_WM_STATE`（13 条）

### 3.0 通用协议（本节对 13 个状态全部生效）

- **属性**：`_NET_WM_STATE`，`ATOM[]`，写在**客户端窗口**（不是 frame）上，`format=32`。
- **客户端请求通道**：ClientMessage → root，`message_type=_NET_WM_STATE`，
  `data[0]` = 动作（0=remove / 1=add / 2=toggle），`data[1]` = 第一原子，`data[2]` = 第二原子（可 0），
  `data[3]` = source indication（1=应用，2=pager），`data[4]` = timestamp。
- **WM 义务**：无论接受还是拒绝，WM 都必须让属性最终反映**真实状态**。拒绝时不得写入请求的原子。
  处理完请求后，WM 必须确保窗口的 `_NET_WM_STATE` 与内部状态机一致（建议：内部状态是唯一真相，属性由状态派生，单向生成）。
- **双原子请求**：`MAXIMIZED_VERT + MAXIMIZED_HORZ` 一次请求很常见（GTK 的 `gtk_window_maximize()`）。
  必须支持 `data[2]` 非零；实现上应作为**单个事务**原子应用，避免中间出现"只有垂直最大化"的一帧。
- **顺序**：`_NET_WM_STATE` 的原子顺序无规范意义，客户端不得依赖；但 WM 输出应稳定排序（按原子名排序），便于测试比对。

### 3.1 `_NET_WM_STATE_MODAL`

- **语义**：模态对话框。WM 应阻止焦点移到其 `WM_TRANSIENT_FOR` 父窗口及其他非子孙窗口。
- **写**：CLIENT 设置（GTK4 对 `gtk_window_set_modal()` 会自动设置）；WM 可通过请求移除，但**不得**自行移除——
  模态是应用的语义，WM 无权撤销。
- **读**：WM（焦点约束）、PAGER（可选视觉标记）。
- **边界**：
  - 无 `WM_TRANSIENT_FOR` 的 modal 窗口：按"对整棵窗口树模态"处理，但必须允许切换到 SHELL 的锁屏/关机对话框
    （系统级 UI 优先于应用模态）。这是产品硬要求：小白不能因为一个模态框卡住而无法关机。
  - 父窗口销毁时必须自动销毁或降级子模态窗口（否则出现无法关闭的孤儿模态框）。
  - 焦点约束实现为"拒绝激活"而不是"抓 X 键盘 grab"——抓 grab 会破坏 SHELL 的全局快捷键与输入法。
- **测试断言**：
  - `T-STA-01`：模态子窗口 + 父窗口，请求激活父窗口被拒绝，焦点留在子窗口。
  - `T-STA-02`：模态窗口存在时按 Win 键，启动器仍可弹出并获得焦点（系统 UI 不被应用模态阻塞）。
  - `T-STA-03`：销毁父窗口后子窗口被销毁或失去 modal 语义，不残留焦点锁定。
  - `T-STA-04`：GTK4 `gtk_window_set_modal(TRUE)` 后 `_NET_WM_STATE` 含 `_NET_WM_STATE_MODAL`（验证 GDK 行为，见风险 R1）。

### 3.2 `_NET_WM_STATE_STICKY`

- **语义**：窗口出现在所有工作区。
- **写**：CLIENT 或 PAGER 请求；WM 落笔。**唯一真相是 `_NET_WM_DESKTOP == 0xFFFFFFFF`**，
  `_NET_WM_STATE_STICKY` 必须与之同步（两者不一致是常见 bug 源）。
- **读**：PAGER、SHELL。
- **边界**：
  - 设置 STICKY 时把 `_NET_WM_DESKTOP` 写成 `0xFFFFFFFF`；取消时写回"当前工作区"索引（不是原工作区，因为原值已丢失——
    如需恢复，WM 在内部记住最后一次具体工作区，取消 sticky 时用它）。
  - 切工作区时 sticky 窗口**不**被 unmap。
  - `_NET_WM_STATE_HIDDEN` 与 STICKY 可共存（sticky 窗口被最小化）。
- **测试断言**：
  - `T-STA-05`：设 STICKY → `_NET_WM_DESKTOP == 0xFFFFFFFF` 且状态含 STICKY。
  - `T-STA-06`：切到工作区 1/2/3，sticky 窗口始终 `IsViewable`。
  - `T-STA-07`：取消 STICKY → 窗口归属切回其最后一次具体工作区，且 `_NET_WM_DESKTOP` 为合法索引。

### 3.3 `_NET_WM_STATE_MAXIMIZED_VERT`

- **语义**：垂直方向最大化（占满 workarea 的高度）。
- **写**：CLIENT/PAGER 请求，WM 落笔。
- **读**：CLIENT（GTK 据此外观切换最大化按钮）、PAGER。
- **边界**：
  - 最大化几何 = 当前工作区 workarea 与窗口所在显示器矩形的**交集**减去该屏 strut。
  - 进入最大化前必须保存"还原几何"（含 frame extents）；连续两次最大化不得覆盖保存值（否则还原到最大化尺寸——经典 bug）。
  - 用户手动拖拽/缩放最大化窗口 → 视为退出最大化（GTK 与用户预期一致），必须移除状态原子并写回新几何。
  - 与 `FULLSCREEN` 互斥：进入全屏时保留最大化状态但不生效，退出全屏后恢复最大化。
  - 最大化窗口不得被 dock 遮挡：几何必须扣 strut。
- **测试断言**：
  - `T-STA-08`：最大化后窗口 `x/y/w/h == workarea`（含 frame extents 补偿，误差 0）。
  - `T-STA-09`：最大化 → 还原 → 几何与最大化前逐像素相同。
  - `T-STA-10`：最大化 → 最大化（幂等）→ 还原，仍回到原始几何。
  - `T-STA-11`：最大化后拖动标题栏 → 状态移除，窗口几何跟随指针。

### 3.4 `_NET_WM_STATE_MAXIMIZED_HORZ`

- **语义/写/读/边界**：同 3.3，方向为水平。
- **补充边界**：与 VERT 同时存在即"完全最大化"；单独 HORZ 是"通栏"布局（少见但必须正确，Firefox 分屏会用到）。
- **测试断言**：
  - `T-STA-12`：双原子单请求（`data[1]=HORZ, data[2]=VERT`）后两者同时存在，且几何一次到位（中间无单轴状态可观测）。
  - `T-STA-13`：仅 HORZ 时宽度 == workarea 宽，高度保持原值。

### 3.5 `_NET_WM_STATE_SHADED`

- **语义**：卷起（只留标题栏）。
- **写**：PAGER/WM 请求；CLIENT 一般不设置。
- **读**：CLIENT（少数应用据此调整）。
- **边界**：
  - **仅对 SSD（服务端装饰）窗口实现**。GTK4/libadwaita 应用默认 CSD，其内容无法被 WM 卷起；
    对这些窗口 WM 必须移除 `_NET_WM_ACTION_SHADE`（见 5.7）并拒绝 SHADED 请求，不得产生"半卷起"的破图。
  - 卷起时窗口 `_NET_WM_STATE` 保留原状态，几何变为 `(x, y, frame_width, titlebar_height)`；客户端窗口高度可为 1 或保持原值但被裁剪——
    **选择**：把客户端窗口高度设为 1 并记录原高度，避免客户端重排（2 GB 机器上重排代价高）。
  - 卷起窗口不可交互（无输入区域），`_NET_WM_STATE_HIDDEN` **不**设置（它仍可见）。
  - 恢复时必须还原精确几何，且不得触发客户端 `ConfigureNotify` 风暴（最多 2 次）。
- **测试断言**：
  - `T-STA-14`：SSD 窗口卷起 → 高度 == 标题栏高，状态含 SHADED，`IsViewable` 为真。
  - `T-STA-15`：CSD 窗口（GTK4）请求 SHADED → 状态不含 SHADED，`_NET_WM_ALLOWED_ACTIONS` 不含 `_NET_WM_ACTION_SHADE`。
  - `T-STA-16`：卷起 → 展开 → 几何与卷起前相同。

### 3.6 `_NET_WM_STATE_SKIP_TASKBAR`

- **语义**：请求任务栏/dock 不显示此窗口。
- **写**：CLIENT（在 map 之前设置最常见）。
- **读**：PAGER（SHELL dock 必须遵守）。
- **边界**：
  - WM 只负责原样保留该原子（不解释、不覆盖）；**过滤动作在 SHELL**。
  - 若窗口在 map 之后才设置该原子，SHELL 必须响应属性变化并移除对应任务项（不能只在启动时读一次）。
  - `SKIP_TASKBAR` 不影响 `_NET_CLIENT_LIST`（窗口仍在列表里）。
  - 不因 `SKIP_TASKBAR` 而改变焦点/叠放行为。
- **测试断言**：
  - `T-STA-17`：窗口带 `SKIP_TASKBAR` 映射 → dock 中无该项，但 `_NET_CLIENT_LIST` 含它。
  - `T-STA-18`：运行中设置 `SKIP_TASKBAR` → 300 ms 内 dock 项消失（属性变化驱动）。
  - `T-STA-19`：移除该原子 → dock 项在 300 ms 内重新出现。

### 3.7 `_NET_WM_STATE_SKIP_PAGER`

- **语义**：请求分页器（工作区缩略图）不显示。
- **写**：CLIENT。**读**：PAGER。
- **边界**：语义与 `SKIP_TASKBAR` 独立，可只设其一。SHELL 的"工作区总览"必须同时遵守两者（任一存在即不显示）。
- **测试断言**：
  - `T-STA-20`：只设 `SKIP_PAGER` → dock 显示该项，工作区总览不显示。
  - `T-STA-21`：两者都设 → 两处都不显示。

### 3.8 `_NET_WM_STATE_HIDDEN`

- **语义**：窗口"若其工作区可见则本应可见，但当前不可见"（即最小化/图标化）。
- **写**：**WM 独占**。客户端不得写（写了 WM 必须忽略并覆盖）。
- **读**：CLIENT（判断自身是否被最小化）、PAGER、任务切换器。
- **边界**：
  - 由 iconify 置位、由 deiconify 清除；`_NET_SHOWING_DESKTOP=1` 时**不**设置（那是另一套机制）。
  - 必须与 ICCCM `WM_STATE = IconicState` **同步**设置，两者不一致会让 GTK 的 `gtk_window_is_active()` 类判断出错。
  - 窗口在非当前工作区但未最小化时**不**设 HIDDEN。
  - 最小化动画期间不得提前清除（动画结束、真正不可见后才清）。
- **测试断言**：
  - `T-STA-22`：iconify → HIDDEN 置位且 `WM_STATE == IconicState`。
  - `T-STA-23`：deiconify → 两者同时清除，窗口 `IsViewable`。
  - `T-STA-24`：切到别的工作区（未最小化）→ 不含 HIDDEN。
  - `T-STA-25`：ShowDesktop 期间不含 HIDDEN（窗口仍 viewable）。

### 3.9 `_NET_WM_STATE_FULLSCREEN`

- **语义**：窗口独占一个显示器，无装饰、无 strut 约束。
- **写**：CLIENT 请求（F11 / 视频播放器 / 游戏）；WM 落笔。
- **读**：CLIENT、PAGER、合成器。
- **边界**：**完整语义见第 8 章**（专章，含进入/退出全流程、frame extents 归零、strut 忽略、dock 隐藏、装饰跳过、恢复顺序）。
- **测试断言**：见第 8.6 节 `T-FS-01` … `T-FS-12`。

### 3.10 `_NET_WM_STATE_ABOVE`

- **语义**：窗口保持在 Normal 层之上。
- **写**：CLIENT/PAGER 请求。
- **读**：PAGER。
- **边界**：
  - 层级模型（自底向顶）：`DESKTOP` < `BELOW` < `NORMAL` < `ABOVE` < `DOCK` < `FULLSCREEN` < `OVERRIDE_REDIRECT`（合成器层，非 X 层）。
  - `ABOVE` **不**能压过 dock 与锁屏（锁屏永远最上）。
  - 与 `BELOW` 互斥：设置一个必须移除另一个。
  - 最大化 + ABOVE 允许共存（某些悬浮工具栏）。
  - ABOVE 窗口失去焦点时不自动降级（与部分 WM 行为不同，明确选择：保持用户设置）。
- **测试断言**：
  - `T-STA-26`：A 设 ABOVE → raise 后 A 在 B 之上；B 被激活后 A 仍在 B 之上。
  - `T-STA-27`：A 设 ABOVE，dock 覆盖区域与 A 相交 → dock 绘制在 A 之上。
  - `T-STA-28`：设 ABOVE 后设 BELOW → ABOVE 原子被移除（互斥）。

### 3.11 `_NET_WM_STATE_BELOW`

- **语义**：保持在 Normal 层之下。
- **写/读**：同 3.10。
- **边界**：BELOW 窗口不得被自动 raise 到正常窗口之上（点击时只给焦点，不抬升）。与 `ABOVE` 互斥。
  BELOW + `DESKTOP` 类型：以 DESKTOP 层级为准（更低）。
- **测试断言**：
  - `T-STA-29`：A 设 BELOW，与 B 重叠 → B 在 A 之上；点击 A 只获得焦点，叠放不变。
  - `T-STA-30`：BELOW 与 ABOVE 互斥（设一个清另一个）。

### 3.12 `_NET_WM_STATE_DEMANDS_ATTENTION`

- **语义**：窗口有未处理事件、希望用户注意，但**不得**抢焦点、**不得**自动抬升。
- **写**：**WM 独占**（按 EWMH，客户端应通过 `_NET_WM_STATE` ClientMessage 的 `action=add` 请求，而**不应**直接写属性）。
  客户端直接写属性时，WM 必须接受该值（兼容性）但视同一次请求处理；WM 在窗口获得焦点后清除。
- **读**：PAGER（任务项闪烁/角标）、SHELL。
- **边界**：
  - WM 收到请求时：置位 + 在 SHELL 侧触发一次通知（`os.ming.Shell1` 内部通道），**不**切换工作区、**不**激活。
  - 窗口获得焦点后 200 ms 内必须清除该原子（留一点时间让 dock 播完动画）。
  - 若窗口在别的工作区，SHELL 的 dock 应显示"该工作区有提醒"角标。
  - 必须限流：同一窗口 5 秒内重复请求只处理一次（防止某些应用每帧请求导致 dock 闪烁）。
  - 与 `_NET_ACTIVE_WINDOW` 拒绝路径联动：被拒绝的激活请求转为 DEMANDS_ATTENTION（见 2.4）。
- **测试断言**：
  - `T-STA-31`：后台窗口请求 attention → 属性置位，`_NET_ACTIVE_WINDOW` 不变，`_NET_CURRENT_DESKTOP` 不变。
  - `T-STA-32`：激活该窗口 → 200 ms 内原子被清除。
  - `T-STA-33`：5 秒内请求 20 次 → dock 动画触发次数 ≤ 1（用 SHELL 侧计数器断言）。

### 3.13 `_NET_WM_STATE_FOCUSED`

- **语义**：窗口当前持有输入焦点。
- **写**：**WM 独占**，与 `_NET_ACTIVE_WINDOW` 在同一时刻更新。
- **读**：CLIENT（GTK4 用它在失焦时把 headerbar 变灰）、主题 CSS 的 `:backdrop` 类。
- **边界**：
  - 与 `_NET_ACTIVE_WINDOW` 必须严格一致：任何时刻"有且仅有一个 managed 窗口"含 FOCUSED（或无窗口）。
  - 焦点在 SHELL 启动器时：启动器不是 managed 窗口（或虽是 managed 但类型特殊），此时**保留**上一个应用的 FOCUSED——
    与 2.4 的规则一致。若启动器也 managed，则两者都会含 FOCUSED，这是可接受的（SHELL 自己处理视觉）。
  - `--replace` 后必须重建该状态，不得出现"没有任何窗口含 FOCUSED"。
- **测试断言**：
  - `T-STA-34`：激活 A → A 含 FOCUSED，B 不含；激活 B → 反转。
  - `T-STA-35`：含 FOCUSED 的窗口数恒 ≤ 1（除 SHELL 弹层场景），跑 100 次焦点切换断言不变。
  - `T-STA-36`：`_NET_ACTIVE_WINDOW` 与 FOCUSED 集合始终一致（同一轮事件内可观测）。

---

## 4. 窗口类型 `_NET_WM_WINDOW_TYPE`（13 条）

### 4.0 通用规则

- **属性**：`_NET_WM_WINDOW_TYPE`，`ATOM[]`，`format=32`，写在客户端窗口上。
- **缺失时**：按 ICCCM 推断——有 `WM_TRANSIENT_FOR` → `DIALOG`；否则 `NORMAL`。
- **多值**：属性可以含多个原子，**第一个**是主类型，后续为修饰。实现必须只用第一个决定层级，但保留整个列表。
- **未知类型**：回退为 `NORMAL`，不得崩溃、不得拒绝管理。
- **层级/装饰/焦点三张表必须由同一张内部表派生**，避免三处独立 if-else 漂移。

| 类型 | 层级 | 装饰 | 可聚焦 | 任务栏 |
|---|---|---|---|---|
| DESKTOP | 最底 | 无 | 否 | 否 |
| DOCK | dock 层 | 无 | 否 | 否 |
| TOOLBAR | normal | 视 hints | 是 | 否 |
| MENU | above | 无 | 是（grab） | 否 |
| UTILITY | normal | 无/轻 | 是 | 否 |
| SPLASH | above | 无 | 否 | 否 |
| DIALOG | normal | 有 | 是 | 是 |
| DROPDOWN_MENU | above | 无 | 是（grab） | 否 |
| POPUP_MENU | above | 无 | 是（grab） | 否 |
| TOOLTIP | 最高（override） | 无 | 否 | 否 |
| NOTIFICATION | above | 无 | 否 | 否 |
| COMBO | above | 无 | 是（grab） | 否 |
| DND | 最高（override） | 无 | 否 | 否 |

### 4.1 `_NET_WM_WINDOW_TYPE_DESKTOP`

- **语义**：桌面背景层，永远在最底，覆盖整屏，不接收焦点。
- **写**：CLIENT（通常是文件管理器或 SHELL 的桌面图标层）。
- **读**：WM（层级）、PAGER（跳过）。
- **边界**：
  - **本项目的选择**：默认**没有** DESKTOP 窗口——壁纸由合成器直接绘制（省一个全屏 ARGB 窗口，2 GB 机器上约省 8 MB 显存 + 一次全屏合成）。
    仅当用户在设置里开启"桌面图标"时，SHELL 才创建一个 DESKTOP 窗口。理由见 ADR-03。
  - DESKTOP 窗口不得被 raise、不得获得焦点、不参与 alt-tab。
  - 若第三方应用（如 Nautilus）创建 DESKTOP 窗口，WM 必须正确置于最底，即使它与壁纸重复（用户可关掉内置壁纸）。
  - 切换工作区时 DESKTOP 窗口不随工作区 unmap（它属于所有工作区）。
- **测试断言**：
  - `T-TYP-01`：DESKTOP 窗口与普通窗口重叠 → 普通窗口在上；点击桌面区域不给 DESKTOP 窗口焦点。
  - `T-TYP-02`：开启桌面图标后存在且仅存在一个 DESKTOP 窗口。
  - `T-TYP-03`：DESKTOP 窗口不在 dock 任务列表、不在 alt-tab 列表。

### 4.2 `_NET_WM_WINDOW_TYPE_DOCK`

- **语义**：停靠面板（dock/顶栏）。通常自述 strut 以预留空间。
- **写**：SHELL（dock 窗口与顶栏窗口）。
- **读**：WM（层级、不装饰、不聚焦、不参与 alt-tab）、其他客户端（通过 strut 间接感知）。
- **边界**：
  - **决策**：dock 是一个**真实的 X11 managed 窗口**，`_NET_WM_WINDOW_TYPE_DOCK` + `_NET_WM_STRUT_PARTIAL`，
    **不是**合成器内部的抽象层。理由见 ADR-01（核心是 `_NET_WORKAREA` 对遗留 X11 客户端的正确性）。
  - DOCK 窗口永不获得键盘焦点（点击 dock 项时焦点直接给目标应用）。
  - DOCK 窗口不接受 `_NET_WM_STATE_FULLSCREEN`；接受 `ABOVE`/`BELOW` 无意义，忽略。
  - 自动隐藏时 strut 必须清零（workarea 立即恢复），否则最大化窗口下方留白。
  - 多显示器：dock 只在其所在显示器上预留 strut（`_NET_WM_STRUT_PARTIAL` 的 start/end 限定该屏范围）。
  - dock 窗口本身崩溃重启时必须重新写 strut 并触发 WM 重算 workarea（WM 需监听属性变化）。
- **测试断言**：
  - `T-TYP-04`：dock 窗口 `_NET_WM_WINDOW_TYPE == _NET_WM_WINDOW_TYPE_DOCK`，且不被装饰（`_NET_FRAME_EXTENTS == 0,0,0,0`）。
  - `T-TYP-05`：点击 dock 项后 `XGetInputFocus` 指向目标应用窗口，而不是 dock。
  - `T-TYP-06`：dock 自动隐藏 → strut 属性值全 0，`_NET_WORKAREA` 恢复全屏。
  - `T-TYP-07`：kill 并重启 SHELL → 300 ms 内 strut 恢复，workarea 正确。

### 4.3 `_NET_WM_WINDOW_TYPE_TOOLBAR`

- **语义**：脱离主窗口的工具栏（如 GIMP 工具箱）。
- **写**：CLIENT。**读**：WM。
- **边界**：层级 normal；通常带 `SKIP_TASKBAR`（由客户端自己设，WM 不代劳）；可聚焦（工具栏可能需要键盘快捷键）；
  若带 `WM_TRANSIENT_FOR` 则跟随父窗口的工作区与最小化。
- **测试断言**：
  - `T-TYP-08`：TOOLBAR 窗口不被装饰；带 `WM_TRANSIENT_FOR` 时随父窗口最小化。

### 4.4 `_NET_WM_WINDOW_TYPE_MENU`

- **语义**：菜单（通常是应用主菜单窗口）。
- **写**：CLIENT。**读**：WM。
- **边界**：above 层；无装饰；不占任务栏；应支持键盘导航但不抢全局焦点；关闭后焦点回到父窗口。
- **测试断言**：
  - `T-TYP-09`：MENU 窗口关闭后焦点回到父窗口；dock 无残留项。

### 4.5 `_NET_WM_WINDOW_TYPE_UTILITY`

- **语义**：工具/调色板类小窗口。
- **写**：CLIENT。**读**：WM。
- **边界**：默认**不**进任务栏（即使客户端没设 `SKIP_TASKBAR`）——这是本项目对小白友好的选择：
  调色板类窗口出现在任务栏会让用户困惑。但必须在 `_NET_WM_ALLOWED_ACTIONS` 里保留 `_NET_WM_ACTION_MINIMIZE`。
  可聚焦；通常无装饰或轻装饰。
- **测试断言**：
  - `T-TYP-10`：UTILITY 窗口默认不出现在 dock（未设 SKIP_TASKBAR 时）。

### 4.6 `_NET_WM_WINDOW_TYPE_SPLASH`

- **语义**：启动画面。
- **写**：CLIENT（老应用）。**读**：WM。
- **边界**：居中显示于光标所在显示器；无装饰；不聚焦；不进任务栏；above 层；应在窗口 map 后至少显示 200 ms
  （避免闪现），但 WM 不主动销毁它——由客户端自己关闭。
- **测试断言**：
  - `T-TYP-11`：SPLASH 窗口几何居中于所在显示器，无 frame extents，无 dock 项。

### 4.7 `_NET_WM_WINDOW_TYPE_DIALOG`

- **语义**：对话框。
- **写**：CLIENT。**读**：WM。
- **边界**：必须有装饰（SSD 时）；可聚焦；进任务栏（除非设 `SKIP_TASKBAR`）；
  若有 `WM_TRANSIENT_FOR`，则永远在父窗口之上（同工作区内），父窗口最小化时一并隐藏。
  无 `WM_TRANSIENT_FOR` 的 dialog 按普通窗口处理，但按 `MODAL` 状态约束焦点。
- **测试断言**：
  - `T-TYP-12`：DIALOG 与其父窗口重叠 → dialog 在上；父窗口最小化 → dialog 也随之不可见；恢复后都在。

### 4.8 `_NET_WM_WINDOW_TYPE_DROPDOWN_MENU`

- **语义**：下拉菜单（菜单栏展开）。
- **写**：CLIENT。**读**：WM。
- **边界**：above 层；无装饰；不聚焦（保持父窗口焦点）；通常 override-redirect（此时 WM 不管，但要确保不误捕获）；
  若被 managed，必须不参与任务栏与 alt-tab。
- **测试断言**：
  - `T-TYP-13`：managed 的 DROPDOWN_MENU 不改变 `_NET_ACTIVE_WINDOW`。

### 4.9 `_NET_WM_WINDOW_TYPE_POPUP_MENU`

- **语义**：上下文菜单（右键菜单）。
- **写**：CLIENT。**读**：WM。
- **边界**：同 4.8；额外要求：必须支持"点击外部关闭"的焦点回退（若客户端依赖 WM 的焦点处理）。
  在 X11 上这类窗口多为 override-redirect + 指针 grab，WM 应**不干预**。
- **测试断言**：
  - `T-TYP-14`：POPUP_MENU（managed 情形）关闭后焦点回到打开前的窗口。

### 4.10 `_NET_WM_WINDOW_TYPE_TOOLTIP`

- **语义**：提示气泡。
- **写**：CLIENT。**读**：WM。
- **边界**：最高层；无装饰；永不聚焦；不进任务栏；**必须**是 override-redirect 或至少不参与焦点管理；
  不得触发 `_NET_ACTIVE_WINDOW` 变化；不因 tooltip 出现而让应用失去 `FOCUSED`。
- **测试断言**：
  - `T-TYP-15`：tooltip 显示期间 `_NET_ACTIVE_WINDOW` 与 FOCUSED 集合不变。

### 4.11 `_NET_WM_WINDOW_TYPE_NOTIFICATION`

- **语义**：系统/应用通知气泡。
- **写**：SHELL 通知守护（本项目通知由 SHELL 自绘，见 D-Bus 文档）；第三方可能也创建。
- **读**：WM。
- **边界**：
  - above 层，位于 dock 之上、全屏之上？——**不全屏之上**。全屏（视频/游戏）时通知必须走"静默队列"，
    由 SHELL 决定是否显示（见 D-Bus `org.freedesktop.Notifications` 的 `suppress` 语义）。WM 层面：全屏时 NOTIFICATION 窗口
    允许存在但不参与合成输出（由 SHELL 控制）。
  - 永不聚焦、不进任务栏、无装饰、不改变 `_NET_ACTIVE_WINDOW`。
  - 多通知堆叠顺序由 SHELL 负责；WM 只保证同层内按创建顺序。
- **测试断言**：
  - `T-TYP-16`：通知出现时焦点与 `_NET_ACTIVE_WINDOW` 不变；通知不在 dock。
  - `T-TYP-17`：全屏窗口存在时，通知窗口不产生可见像素（SHELL 抑制），且不打断全屏几何。

### 4.12 `_NET_WM_WINDOW_TYPE_COMBO`

- **语义**：下拉框展开的列表（GTK combo popup）。
- **写**：CLIENT。**读**：WM。
- **边界**：above 层；无装饰；不聚焦；多为 override-redirect。若 managed，不得改变焦点。
- **测试断言**：
  - `T-TYP-18`：COMBO 窗口不改变 `_NET_ACTIVE_WINDOW`，关闭后焦点不变。

### 4.13 `_NET_WM_WINDOW_TYPE_DND`

- **语义**：拖放过程中的拖影窗口。
- **写**：CLIENT。**读**：WM。
- **边界**：最高层；无装饰；无输入（不接收事件，`input=False` in `WM_HINTS`）；不聚焦；
  必须在拖放结束后由客户端销毁；WM 不得对其做吸附/平铺/最大化。
- **测试断言**：
  - `T-TYP-19`：DND 窗口不接收输入焦点，不触发任何 `_NET_WM_STATE` 变化。

---

## 5. 布局与几何（12 条）

### 5.1 `_NET_WM_STRUT`

- **类型**：`CARDINAL[4]` = `(left, right, top, bottom)`，写在客户端窗口（dock）。
- **语义**：从**屏幕四条边**各预留多少像素（宽度/高度），**贯穿整条边**。
- **写**：SHELL（dock/顶栏）。**读**：WM。
- **边界**：
  - 这是 `_NET_WM_STRUT_PARTIAL` 的旧式退化版本；**同时写两者**，且 `_NET_WM_STRUT_PARTIAL` 必须是权威值。
    只写 `_NET_WM_STRUT` 会让多显示器/部分长度场景失效。
  - 单位是像素，相对于**整个屏幕**（X screen），不是显示器。
  - 全 0 表示不预留。隐藏 dock 必须写 0（不是删除属性）。
  - 超过屏幕尺寸的值被裁剪到屏幕尺寸（防止恶意/错误值把 workarea 打成 0）。
- **测试断言**：
  - `T-GEO-01`：dock 高 64 贴底 → `_NET_WM_STRUT == 0,0,0,64`。
  - `T-GEO-02`：值 99999 → WM 裁剪，workarea 高度 ≥ 1（不回绕）。
  - `T-GEO-03`：隐藏 dock → 属性存在且为 `0,0,0,0`（不是缺失）。

### 5.2 `_NET_WM_STRUT_PARTIAL`

- **类型**：`CARDINAL[12]` = `(left, right, top, bottom, left_start_y, left_end_y, right_start_y, right_end_y, top_start_x, top_end_x, bottom_start_x, bottom_end_x)`。
- **语义**：同 strut，但可限定每条边预留区的**起止范围**（多显示器下只占一块屏）。
- **写**：SHELL。**读**：WM。
- **边界**：
  - 单显示器时 `start/end` 必须覆盖整条边（`0 .. W-1` / `0 .. H-1`），否则 workarea 计算会漏掉一部分。
  - 多显示器时，dock 只在自己那块屏上：bottom 预留 `dock_height`，`bottom_start_x/bottom_end_x` = 该屏的 x 范围。
  - 同一屏同一侧有多个 strut 时取 **max**（不是求和）。
  - strut 与窗口实际几何**不需要**一致（客户端可声明与实际位置不同的 strut），WM 必须按声明值计算 workarea——
    这是规范要求，也是"dock 半透明悬浮不占位"这类设计的实现基础。
  - **多显示器 + 负坐标**（副屏在主屏左侧）：`start_x` 可能为负，但属性是 CARDINAL（无符号）→ 必须用
    "屏幕坐标系"（相对 X screen 原点，恒 ≥ 0）。这是 R3 风险点，见第 12 章。
- **测试断言**：
  - `T-GEO-04`：双屏（1920+1920 并排），dock 只在右屏底部 → bottom strut 生效，左屏 workarea 高度不变。
  - `T-GEO-05`：dock 在右屏 → `bottom_start_x == 1920`，`bottom_end_x == 3839`。
  - `T-GEO-06`：两个 dock 同时声明 bottom strut（不同高度）→ workarea 扣 max。
  - `T-GEO-07`：strut_partial 与 strut 冲突时以 partial 为准（构造 strut=64、partial=32 → workarea 扣 32）。

### 5.3 `_NET_FRAME_EXTENTS`

- **类型**：`CARDINAL[4]` = `(left, right, top, bottom)`，写在**客户端窗口**上。
- **语义**：WM 在客户端窗口四周加的边框厚度（含标题栏）。CSD 窗口应为 `0,0,0,0`。
- **写**：WM。必须在**客户端窗口 map 之前**写好（客户端首次 `ConfigureNotify` 时就可能读它来定位自己的弹出层）。
- **读**：CLIENT（计算弹出菜单/子窗口的绝对坐标，这是 GTK4 `gtk_popover` 定位的关键）、PAGER。
- **边界**：
  - 与 `_GTK_FRAME_EXTENTS`（GTK 私有，语义相同但由 GTK 自己设）并存时必须一致；本项目对 CSD 窗口两者都为 0。
  - 重装饰（切换主题/标题栏高度变化）后必须重写。
  - 全屏时归零（见第 8 章）。
  - 窗口销毁前不需要清理。
  - **顺序硬约束**：`_NET_FRAME_EXTENTS` 写入 → `ReparentWindow` → `MapWindow` → 首次 `ConfigureNotify`。
    顺序错会让 GTK 的 popover 偏移一个标题栏高度（真实 bug，见风险 R2）。
- **测试断言**：
  - `T-GEO-08`：SSD 窗口 map 前属性已存在，值 = 实际边框（用 `xwininfo -frame` 交叉验证）。
  - `T-GEO-09`：CSD 窗口（GTK4 应用）`_NET_FRAME_EXTENTS == 0,0,0,0`，且 GTK popover 位置误差 0 px。
  - `T-GEO-10`：全屏时 `_NET_FRAME_EXTENTS == 0,0,0,0`。

### 5.4 `_NET_WM_DESKTOP`

- **类型**：`CARDINAL`，客户端窗口。
- **语义**：窗口所属工作区索引；`0xFFFFFFFF` = 所有工作区（sticky）。
- **写**：WM（响应客户端 ClientMessage 请求：`data[0]=desktop`，`data[1]=source`）。
- **读**：PAGER、CLIENT。
- **边界**：
  - 与 `_NET_WM_STATE_STICKY` 双向同步（见 3.2）。
  - 请求值 ≥ `_NET_NUMBER_OF_DESKTOPS` 时拒绝并保持原值（不得自动新建工作区——对小白来说静默新建工作区是灾难）。
  - 移动窗口到其他工作区时，若该窗口是当前焦点，焦点应随之切换或回退到当前工作区的下一个窗口（**选择**：焦点留在当前工作区，
    回退到该工作区的下一个窗口；不跟随窗口走）。理由：跟随会让用户"莫名其妙被带到另一个桌面"。
  - 窗口 map 前未设该属性 → 归属当前工作区，并写入属性（不能留空）。
- **测试断言**：
  - `T-GEO-11`：map 前未设 → map 后属性 == 当前工作区索引。
  - `T-GEO-12`：请求工作区 99 → 拒绝，属性不变，焦点不变。
  - `T-GEO-13`：移动焦点窗口到工作区 2 → `_NET_CURRENT_DESKTOP` 不变，焦点落在工作区 0 的另一个窗口。

### 5.5 `_NET_MOVERESIZE_WINDOW`

- **类型**：ClientMessage → root，`data[0]` = `gravity | flags`（低 8 位 gravity，bit8-11 为 static/… 标志位），
  `data[1]=x`，`data[2]=y`，`data[3]=w`，`data[4]=h`。
- **语义**：带 gravity 的移动+缩放，语义与 ICCCM `ConfigureRequest` 一致但可在不重定向的情况下请求。
- **写**：CLIENT/PAGER。**读**：WM。
- **边界**：
  - 未设的标志位表示"该维度保持当前值"（例如只给 x/y，不给 w/h）。
  - 必须遵守 `WM_NORMAL_HINTS` 的 min/max/aspect/resize-inc（见 6.2）。
  - 对最大化/全屏窗口的请求：忽略几何部分（或先退出最大化），**不得**产生"最大化但尺寸被改"的非法状态。
  - 负坐标允许（多屏副屏在左上），不得 clamp 到 0。
  - gravity 影响的是"哪个参考点不动"，实现必须支持 `NorthWest`/`Center`/`Static` 三类常用值，其余退化为 `NorthWest`。
- **测试断言**：
  - `T-GEO-14`：只给 x/y 的请求 → 尺寸不变。
  - `T-GEO-15`：请求超过 max size → 被裁剪到 `PMaxSize`。
  - `T-GEO-16`：副屏负坐标（x=-1000）→ 窗口实际在 -1000，不被 clamp。
  - `T-GEO-17`：对最大化窗口请求 moveresize → 先退出最大化再应用（或整体忽略），不出现非法状态。

### 5.6 `_NET_CLOSE_WINDOW`

- **类型**：ClientMessage → root，`data[0]=timestamp`，`data[1]=source indication`。
- **语义**：请求优雅关闭窗口（等价于点关闭按钮）。
- **写**：PAGER/SHELL。**读**：WM。
- **边界**：
  - **必须**优先走 `WM_DELETE_WINDOW`（见 6.1）：先发 ClientMessage 给客户端；客户端在 **5 秒**内未销毁窗口才升级处理。
  - 升级策略：SHELL 弹"应用无响应"对话框（等待 / 强制结束），**不自动 kill**。
  - 客户端未声明 `WM_DELETE_WINDOW` → 直接 `XKillClient`？——**不**。选择：弹确认框让用户决定，
    因为 `XKillClient` 会丢失未保存数据，与"危险操作需确认"的产品原则冲突。
  - 幂等：重复 close 请求不重复弹框（同一窗口 5 秒内只处理一次）。
  - 时间戳用于焦点/激活判定，不参与关闭决策。
- **测试断言**：
  - `T-GEO-18`：正常应用收到 close → 收到 `WM_DELETE_WINDOW` ClientMessage，窗口在 1 s 内销毁。
  - `T-GEO-19`：故意 hang 的应用 → 5 s 后出现确认对话框；选"等待"则窗口仍在。
  - `T-GEO-20`：5 s 内重复 close 10 次 → 只出现 1 个对话框。
  - `T-GEO-21`：未声明 `WM_DELETE_WINDOW` 的窗口 → 弹确认，不静默 kill。

### 5.7 `_NET_WM_ALLOWED_ACTIONS`

- **类型**：`ATOM[]`，客户端窗口。
- **语义**：WM 声明该窗口当前允许哪些操作（用于 PAGER 菜单的启用/禁用）。
- **写**：WM。在 manage 完成时写一次，之后在任何影响可用性的状态变化后重写（最大化/全屏/类型/装饰模式）。
- **读**：PAGER（右键菜单灰化）、SHELL 窗口菜单、测试。
- **边界**：
  - 全集（12 个，原子名必须写全，不得使用 `MAXIMIZE_*` 之类的简写）：
    `_NET_WM_ACTION_MOVE`、`_NET_WM_ACTION_RESIZE`、`_NET_WM_ACTION_MINIMIZE`、`_NET_WM_ACTION_SHADE`、
    `_NET_WM_ACTION_STICK`、`_NET_WM_ACTION_MAXIMIZE_HORZ`、`_NET_WM_ACTION_MAXIMIZE_VERT`、
    `_NET_WM_ACTION_FULLSCREEN`、`_NET_WM_ACTION_CHANGE_DESKTOP`、`_NET_WM_ACTION_CLOSE`、
    `_NET_WM_ACTION_ABOVE`、`_NET_WM_ACTION_BELOW`。
  - **CSD 窗口必须移除 `_NET_WM_ACTION_SHADE`**（见 3.5）。
  - DOCK/DESKTOP/TOOLTIP/NOTIFICATION/DND 类型：只保留 `_NET_WM_ACTION_CLOSE`（DOCK 连 CLOSE 也不保留，允许为空）。
  - 全屏窗口：移除 `_NET_WM_ACTION_MAXIMIZE_HORZ`、`_NET_WM_ACTION_MAXIMIZE_VERT`、`_NET_WM_ACTION_RESIZE`、
    `_NET_WM_ACTION_ABOVE`、`_NET_WM_ACTION_BELOW`；保留 `_NET_WM_ACTION_FULLSCREEN`（用于退出）、
    `_NET_WM_ACTION_CLOSE`、`_NET_WM_ACTION_MINIMIZE`。
  - 除 DOCK 外，列表必须非空（至少 `_NET_WM_ACTION_CLOSE`），否则 PAGER 会认为窗口不可操作。
- **测试断言**：
  - `T-GEO-22`：普通 SSD 窗口含全部 12 个 action 原子（逐原子断言，见上方全集）。
  - `T-GEO-23`：GTK4 CSD 窗口不含 `_NET_WM_ACTION_SHADE`。
  - `T-GEO-24`：全屏窗口不含 `_NET_WM_ACTION_MAXIMIZE_HORZ`/`_NET_WM_ACTION_MAXIMIZE_VERT`/`_NET_WM_ACTION_RESIZE`，
    含 `_NET_WM_ACTION_FULLSCREEN` 与 `_NET_WM_ACTION_CLOSE`。
  - `T-GEO-25`：退出全屏后 action 集合恢复到进入前的值（逐条相等）。

### 5.8 `_NET_WM_PID`

- **类型**：`CARDINAL`，客户端窗口。
- **语义**：创建窗口的进程 PID（用于资源归属、诊断、结束进程）。
- **写**：CLIENT（GTK/Qt/Electron 默认都设）。**读**：WM、SHELL、系统监视器、诊断工具。
- **边界**：
  - WM **不得**依赖它做任何安全决策（客户端可以撒谎，且 PID 会被复用）。
  - 结束进程前必须校验：读 `/proc/<pid>/stat` 的 starttime 与记录值一致，且 `_NET_WM_PID` 与窗口属主（`XGetWindowProperty`
    的 `uid` 不可得，改用 `/proc/<pid>/cwd` + X11 连接归属校验）。
  - 缺失时不推断（不要猜）。
  - 沙箱应用（Flatpak）里 PID 是沙箱内 PID → 必须结合 `_NET_WM_PID` + cgroup 路径映射，否则会杀错进程。
    v1 策略：无法确认时只提供"强制关闭窗口"（`XKillClient`），不提供"结束进程"。
- **测试断言**：
  - `T-GEO-26`：GTK4 应用窗口的 `_NET_WM_PID` == 其真实 PID。
  - `T-GEO-27`：伪造 `_NET_WM_PID`（指向 init）时，SHELL 不提供"结束进程"选项。
  - `T-GEO-28`：PID 复用场景（构造 starttime 不匹配）→ 拒绝 kill，返回错误。

### 5.9 `_NET_WM_ICON`

- **类型**：`CARDINAL[]`，每张图 = `(width, height, argb_pixels[w*h])`，多张图首尾相连。
- **语义**：窗口图标（ARGB，非预乘）。
- **写**：CLIENT。**读**：PAGER、SHELL（dock/alt-tab）。
- **边界**：
  - 内存上限：**只解析前 4 张、每张最大 256×256**；总字节上限 1 MB。超出部分忽略。
    2 GB 机器上某些 Electron 应用会塞 512×512 图标，全量解析会造成明显卡顿（真实风险 R4）。
  - 优先选最接近 dock 图标尺寸（32/48）的一张；无合适尺寸则缩放。
  - 缺失时回退链：`_NET_WM_ICON` → `WM_CLASS` 查 `.desktop` 的 `Icon=` → 通用占位图标（唯一一个，不得有多种占位）。
  - 属性变化需监听（部分应用启动后才设图标）。
  - 全透明图标（alpha 全 0）视为缺失，避免 dock 出现空白格。
- **测试断言**：
  - `T-GEO-29`：带 48×48 图标的窗口在 dock 中显示正确像素（哈希比对 PNG 快照）。
  - `T-GEO-30`：512×512 图标 → 解析被跳过，回退到 `.desktop` 图标，内存增量 < 1 MB。
  - `T-GEO-31`：无图标窗口 → 显示唯一占位图标（哈希与其它无图标窗口一致）。

### 5.10 `_NET_WM_USER_TIME`

- **类型**：`CARDINAL`，客户端窗口（可选 `_NET_WM_USER_TIME_WINDOW` 代理窗口）。
- **语义**：该窗口最后一次**用户交互**的 X 时间戳。用于焦点窃取防护。
- **写**：CLIENT。**读**：WM。
- **边界**：
  - `0` = 无用户活动时间 → 映射时**不**抢焦点。
  - `1` = 客户端明确表示"永不希望获得焦点"（tooltip/通知类）→ 即使被请求激活也拒绝。
  - 其它值 = X 服务器时间戳，必须与 `_NET_ACTIVE_WINDOW` 请求里的时间戳比较。
  - `_NET_WM_USER_TIME_WINDOW` 存在时从代理窗口读（用于客户端把时间戳存在不可见窗口上的场景）。
  - WM 不得写这个属性（它是客户端自述）；WM 只在内部维护"当前焦点窗口的用户时间"用于比较。
- **测试断言**：
  - `T-GEO-32`：新映射窗口 `user_time=0` → 不获得焦点，当前焦点不变。
  - `T-GEO-33`：`user_time=1` 的窗口请求激活 → 被拒绝。
  - `T-GEO-34`：正常时间戳（新于当前焦点时间）→ 激活成功。

### 5.11 `_NET_RESTACK_WINDOW`

- **类型**：ClientMessage → root，`data[0]=source`，`data[1]=sibling window`，`data[2]=detail`
  （`Above`=0、`Below`=1、`TopIf`=2、`BottomIf`=3、`Opposite`=4，取值同 `XConfigureWindow` 的 stack_mode）。
- **语义**：在不改变几何的前提下调整叠放。
- **写**：CLIENT/PAGER。**读**：WM。
- **边界**：
  - 必须尊重层级：ABOVE 窗口不能通过 restack 掉到 NORMAL 之下；BELOW 同理。层级优先于 restack 请求。
  - sibling 已销毁 → 忽略请求（吞 BadWindow），不崩溃。
  - detail 越界 → 忽略。
  - 成功后必须同轮更新 `_NET_CLIENT_LIST_STACKING`。
  - 全屏窗口存在时：普通窗口的 restack 被忽略（全屏独占）。
- **测试断言**：
  - `T-GEO-35`：restack Above B → A 紧跟 B 之上，`_NET_CLIENT_LIST_STACKING` 同轮反映。
  - `T-GEO-36`：对 BELOW 窗口 restack Above 正常窗口 → 被层级约束压制，仍在下方。
  - `T-GEO-37`：sibling 为已销毁 XID → 无 X 错误、无崩溃、叠放不变。

### 5.12 `_NET_REQUEST_FRAME_EXTENTS`

- **类型**：ClientMessage → root，`data[0]=source`。
- **语义**：客户端在**映射前**询问"你打算给我加多厚的边框"，用于计算初始位置。
- **写**：CLIENT 发请求；WM 响应——把 `_NET_FRAME_EXTENTS` 写到该客户端窗口上（窗口尚未 map 也必须可写）。
- **读**：CLIENT。
- **边界**：
  - 必须响应**未映射**的窗口（属性写在未 map 窗口上是合法的）。
  - 响应必须同步完成（客户端可能在 `XSync` 后立即读）。
  - 对 CSD 窗口（已设 `_GTK_FRAME_EXTENTS` 或 `_MOTIF_WM_HINTS` decorations=0）返回 `0,0,0,0`。
  - 若 WM 决定不给装饰（override-redirect / DOCK），也返回 `0,0,0,0`，不得静默不响应（客户端会超时等待）。
- **测试断言**：
  - `T-GEO-38`：未映射窗口请求 → 属性在 50 ms 内出现且值正确。
  - `T-GEO-39`：CSD 窗口请求 → 返回 0,0,0,0。
  - `T-GEO-40`：请求后客户端按 `x - left, y - top` 定位，实测窗口外框位置误差 0 px。

---

## 6. ICCCM 核心（7 组）

### 6.1 `WM_PROTOCOLS`（`WM_DELETE_WINDOW` / `WM_TAKE_FOCUS` / `_NET_WM_PING`）

- **类型**：`ATOM[]`，客户端窗口。客户端声明它理解哪些协议。
- **写**：CLIENT 在 map 前设置。**读**：WM。
- **边界**：
  - `WM_DELETE_WINDOW`：WM 必须优先用它关窗（见 5.6）；未声明才降级到确认框。
  - `WM_TAKE_FOCUS`：仅对"自己管理焦点的"老式客户端使用（ICCCM 的全局焦点模型）。GTK/Qt 不需要。
    WM 发送时 `data[0]=timestamp`、`data[1]=WM_TAKE_FOCUS`。
    **本项目策略**：只在窗口声明了 `WM_TAKE_FOCUS` **且** `WM_HINTS.input == False` 时发送，避免给 GTK 应用发多余消息
    （某些 GTK4 版本收到后会重复触发 `focus-in` 事件，导致输入法状态抖动，见风险 R5）。
  - `_NET_WM_PING`：见第 7 章专章。
  - 三个协议可以并存；WM 必须按"声明了才发"的原则处理，绝不假设。
  - 协议列表在运行期变化时 WM 需重新读取（少数应用后设）。
- **测试断言**：
  - `T-ICC-01`：声明 `WM_DELETE_WINDOW` 的窗口收到 close → 收到 ClientMessage 且未被 kill。
  - `T-ICC-02`：未声明的窗口 → 不发送 `WM_DELETE_WINDOW`（用 xtrace 断言无该 ClientMessage）。
  - `T-ICC-03`：GTK4 应用（`input=True`）不收到 `WM_TAKE_FOCUS`。
  - `T-ICC-04`：声明 `_NET_WM_PING` 的窗口收到 ping 并在 1 s 内回显。

### 6.2 `WM_NORMAL_HINTS`（`WM_SIZE_HINTS`）

- **类型**：`WM_SIZE_HINTS` 结构（32 位字段序列 + flags）。
- **语义**：尺寸约束：`PMinSize`、`PMaxSize`、`PResizeInc`、`PAspect`、`PBaseSize`、`PWinGravity`。
- **写**：CLIENT。**读**：WM。
- **边界**：
  - 约束应用顺序（必须固定，否则不同 WM 行为不一致）：`min/max` → `base_size` → `resize_inc` → `aspect`。
  - `PResizeInc`：终端模拟器（xterm 类）靠它保证字符格对齐；违反会产生"半个字符"的破图。
    **实现**：`w = base_w + floor((w - base_w) / inc_w) * inc_w`，且结果必须仍满足 min/max。
  - `PAspect`：`min_aspect`/`max_aspect` 是 `(num, den)` 对，判定用 `w * den` vs `h * num`，**用整数乘法避免浮点误差**。
  - `PWinGravity`：`StaticGravity`（10）表示客户端自己管位置，WM 不得移动窗口。
    本项目：`StaticGravity` 窗口在最大化/平铺时按普通窗口处理（但仍记录原 gravity 以便还原）。
  - 约束冲突（min > max，或 aspect 与 min 矛盾）：以 min 为准，记 warning，不得死循环。
  - 交互缩放时必须实时应用约束（拖动过程中就吸附），不是松手后才修正。
- **测试断言**：
  - `T-ICC-05`：`PResizeInc=8` 的窗口缩放到 803 → 实际宽 800（且满足 min）。
  - `T-ICC-06`：`PAspect 16:9` 的窗口缩放 → 比例误差 ≤ 1 px，全程无浮点累积漂移。
  - `T-ICC-07`：`min=max=800×600` 的窗口最大化 → 仍为 800×600（居中），状态不含 MAXIMIZED（或含但几何受限，二者择一并记录）。
  - `T-ICC-08`：`PWinGravity=Static` 的窗口在 workarea 变化时不被移动。

### 6.3 `WM_HINTS`（`WM_HINTS` 结构）

- **语义**：`flags` + `input`、`initial_state`、`icon_pixmap`、`icon_window`、`icon_position`、`window_group`、`urgency`。
- **写**：CLIENT。**读**：WM。
- **边界**：
  - `UrgencyHint`：置位等价于 `DEMANDS_ATTENTION`。WM 必须把它转换成 `_NET_WM_STATE_DEMANDS_ATTENTION`（两套机制并存，
    老应用只会设 `UrgencyHint`）。清除时机同 3.12。
  - `InputHint` + `input=False`：窗口不接收键盘焦点 → WM 不聚焦它（用于 tooltip/纯显示窗口）。
    这类窗口**允许** `WM_TAKE_FOCUS`（见 6.1）。
  - `StateHint` + `initial_state=IconicState`：窗口 map 时应**直接**以最小化状态出现，不得先闪现再最小化。
    实现：map 后立即 unmap 并置 `HIDDEN`，且不产生可见帧（合成器不提交该帧）。
  - `IconicState` 与 `_NET_WM_STATE_HIDDEN` 必须同步。
  - `window_group`：同组窗口在任务栏可聚合（v1 不做聚合，但必须保留属性不被覆盖）。
  - `icon_window`：v1 不支持独立图标窗口，忽略（记 debug 日志）。
- **测试断言**：
  - `T-ICC-09`：`UrgencyHint` 置位 → 出现 `DEMANDS_ATTENTION`，不抢焦点。
  - `T-ICC-10`：`input=False` 的窗口被请求激活 → 焦点不变。
  - `T-ICC-11`：`initial_state=Iconic` → 窗口出现即为 HIDDEN，无可见帧（帧计数器断言）。
  - `T-ICC-12`：`WM_STATE` 与 `HIDDEN` 始终同步（100 次随机 iconify/deiconify）。

### 6.4 `WM_CLASS`

- **类型**：两个以 `\0` 结尾的字符串：`instance`（小写、程序名）、`class`（首字母大写）。
- **写**：CLIENT。**读**：SHELL（把窗口映射到 `.desktop` 文件、图标、应用名）。
- **边界**：
  - 匹配策略（优先级）：`StartupWMClass`（.desktop 里显式声明）→ `WM_CLASS.class` 精确 → `WM_CLASS.instance` 精确 →
    `.desktop` 文件名（去 `.desktop`）→ 大小写不敏感比较 → 失败则用 `WM_CLASS.class` 原样显示。
  - 必须处理 `instance` 与 `class` 相同、`class` 为空、只含一个字符串（畸形）的情况。
  - 属性可能在 map 后才设（少数 Electron 应用）；SHELL 需监听变化并更新 dock 项。
  - 不得因为匹配失败就不显示窗口（必须有兜底）。
- **测试断言**：
  - `T-ICC-13`：`StartupWMClass` 匹配优先于 `WM_CLASS` 精确匹配。
  - `T-ICC-14`：畸形 `WM_CLASS`（单字符串）→ 不崩溃，dock 显示兜底名。
  - `T-ICC-15`：map 后修改 `WM_CLASS` → dock 项 300 ms 内更新图标与名称。

### 6.5 `WM_STATE`

- **类型**：`WM_STATE` 结构（`state` + `icon_window`），写在客户端窗口。
- **语义**：ICCCM 的窗口状态：`WithdrawnState`(0)、`NormalState`(1)、`IconicState`(3)。
- **写**：**WM 独占**。**读**：CLIENT（判断自身是否可见/最小化）、老式工具。
- **边界**：
  - manage 时写 `NormalState`；iconify 时 `IconicState`；unmanage 时删除属性（不写 `Withdrawn`——按 ICCCM，unmanage 应删除）。
  - 必须与 `_NET_WM_STATE_HIDDEN` 同步（见 3.8）。
  - 切工作区导致的不可见**不**改变 `WM_STATE`（仍是 Normal）。
  - `WM_STATE` 缺失的窗口：WM 首次 manage 时必须补写，否则某些客户端会认为自己未被管理。
- **测试断言**：
  - `T-ICC-16`：manage 后 `WM_STATE == NormalState`。
  - `T-ICC-17`：iconify → `IconicState`；deiconify → `NormalState`。
  - `T-ICC-18`：切工作区（未最小化）→ 仍为 `NormalState`。
  - `T-ICC-19`：unmanage 后属性不存在（不是 0）。

### 6.6 `WM_TRANSIENT_FOR`

- **类型**：`WINDOW`，客户端窗口。
- **语义**：本窗口是某窗口的临时子窗口（对话框/工具窗），生命周期与叠放跟随父窗口。
- **写**：CLIENT。**读**：WM。
- **边界**：
  - 父窗口必须在**同一工作区**；父窗口切工作区时子窗口跟随（写回两者的 `_NET_WM_DESKTOP`）。
  - 父窗口最小化 → 子窗口一并隐藏（但**不**给子窗口设 HIDDEN——用内部标记，避免子窗口误报自己被最小化）。
  - 父窗口销毁 → 子窗口：若有 `WM_DELETE_WINDOW` 则发 close；否则 `XKillClient` 其连接？——
    **选择**：发 close，5 秒后仍存在则交给用户决定（与 5.6 一致）。理由同 5.6。
  - 循环引用（A transient for B，B transient for A）→ 检测并打断（只保留第一个），不得无限递归。
  - 父窗口在别的显示器：子窗口跟随到父窗口所在显示器居中。
  - `_NET_WM_STATE_MODAL` 的焦点约束依赖此属性。
- **测试断言**：
  - `T-ICC-20`：父窗口切工作区 → 子窗口跟随，两者 `_NET_WM_DESKTOP` 相同。
  - `T-ICC-21`：父窗口最小化 → 子窗口不可见但 `_NET_WM_STATE` **不含** HIDDEN。
  - `T-ICC-22`：循环 transient 引用 → 无栈溢出、无死循环（10 s 内完成 manage）。
  - `T-ICC-23`：父窗口销毁 → 子窗口收到 close 请求。

### 6.7 `WM_NAME` / `_NET_WM_NAME`

- **类型**：`WM_NAME` = `STRING`/`COMPOUND_TEXT`（Latin-1 近似）；`_NET_WM_NAME` = `UTF8_STRING`。另 `_NET_WM_ICON_NAME` / `WM_ICON_NAME`。
- **语义**：窗口标题。
- **写**：CLIENT。**读**：WM（标题栏）、SHELL（dock 项、alt-tab）、无障碍。
- **边界**：
  - **优先 `_NET_WM_NAME`**（UTF8）；缺失时回退 `WM_NAME`（按 Latin-1/COMPOUND_TEXT 解码，失败则用原始字节的安全表示）。
  - 空字符串合法（显示为应用名而不是空标题栏）。
  - 长度上限：显示时截断到 256 字节 UTF-8（按字符边界）；**属性本身不截断**（客户端数据不动）。
  - 标题变化必须实时反映到标题栏与 dock（300 ms 内），这是用户最敏感的反馈之一（浏览器标签页标题）。
  - 更新必须与 `_NET_CLIENT_LIST_STACKING` 无耦合，只影响显示层。
- **测试断言**：
  - `T-ICC-24`：只有 `_NET_WM_NAME`（中文）→ 标题栏正确显示，无乱码。
  - `T-ICC-25`：只有 `WM_NAME`（Latin-1）→ 正确解码，无替换字符。
  - `T-ICC-26`：`_NET_WM_NAME` 为 1000 字节 → 显示截断到 ≤256 字节且 UTF-8 合法，属性原值不变。
  - `T-ICC-27`：运行中改标题 → 标题栏与 dock 项 300 ms 内更新。

---

## 7. `_NET_WM_PING` 心跳机制（专章）

### 7.1 目的

识别**事件循环卡死**（不是"忙"）的客户端，让用户能看到"这个应用没响应"，并**给用户选择权**。
在 2 GB / 老 CPU 机器上，一个卡死的客户端会持续占用 CPU 并让合成器掉帧，因此检测必须廉价且准确。

### 7.2 协议

1. WM 向客户端窗口发送 ClientMessage：
   - `type = ClientMessage`
   - `window = 客户端窗口`
   - `message_type = WM_PROTOCOLS`
   - `format = 32`
   - `data[0] = 时间戳（当前 X 服务器时间）`
   - `data[1] = _NET_WM_PING`
   - `data[2] = 客户端窗口`
2. 客户端必须把它**原样回显**给 root 窗口（`window = root`，`message_type = WM_PROTOCOLS`，字段不变）。
   GTK4/GDK 在 `GdkX11Surface` 内部处理该协议，应用无需感知（**待实测，见 R1**）。
3. WM 收到回显 → 该窗口存活，清除计时器。

### 7.3 发送条件（必须全部满足）

- 窗口已被 manage 且 `IsViewable`（或处于 Iconic 但仍有连接）；
- 窗口的 `WM_PROTOCOLS` **包含** `_NET_WM_PING`（未声明的窗口**永不** ping，否则必然误判）；
- 距窗口 map 完成已超过 **grace 期 15 秒**（应用启动期可能长时间阻塞在初始化，特别是 Electron/Java）；
- WM 当前**没有**对目标窗口持有活动 grab（见 7.5）；
- 该窗口不在 `_NET_WM_STATE_FULLSCREEN` 的"首帧渲染宽限"内（进入全屏后 10 秒内不 ping）。

### 7.4 计时参数（冻结值）

| 参数 | 值 | 说明 |
|---|---|---|
| `PING_INTERVAL` | 5 s | 每窗口的 ping 周期 |
| `PING_TIMEOUT` | 12 s | 单次 ping 的等待上限（≈2.4 个周期，容忍一次调度抖动） |
| `MAP_GRACE` | 15 s | 窗口 map 后的静默期 |
| `RESUME_GRACE` | 8 s | 从挂起/休眠恢复后、或 `SIGSTOP`/`SIGCONT` 后的静默期 |
| `RESIZE_GRACE` | 1 s | 用户交互缩放结束后的静默期 |
| `HUNG_DIALOG_DELAY` | 3 s | 超时后再等 3 s 才弹"无响应"框（避免一瞬卡顿就弹窗） |
| `MAX_CONCURRENT_PINGS` | 8 | 同时在途的 ping 上限（2 GB 机器上限制内存与 xcb 请求队列） |

- 所有计时基于 `CLOCK_MONOTONIC`，不依赖墙钟（休眠会跳变）。
- ping 必须**均匀错峰**：把窗口按 XID 哈希分散到 `PING_INTERVAL` 的时间槽，禁止同一 tick 给全部窗口发 ping
  （否则每个周期一次 60 个请求的突发，在软件渲染下会造成可观测掉帧）。

### 7.5 不能误杀 / 不能误报的硬规则

1. **WM 自己的 grab 期间不发 ping**：用户拖动窗口/交互缩放时，WM 持有 X server grab，客户端无法处理事件。
   这段时间内所有计时器**暂停**（不是延后），grab 结束后重置该窗口的计时。
2. **客户端在 modal grab 中不算卡死**：若窗口或其祖先持有键盘/指针 grab 且 grab 时间 < 30 s，视为正常。
3. **首次 ping 前必须确认客户端曾回显过**：若一个窗口连续 3 次 ping 无回显且从未回显过，则标记
   `ping_unsupported`（而非 `hung`）——这说明客户端虽然声明了协议但实现有误，此时**降级为不 ping**，
   永不弹无响应框。这是防止误杀的关键兜底。
4. **永不自动 kill**：超时只产生 UI 提示，动作（等待 / 强制结束）必须由用户点击。
5. **结束进程前的校验**（防止 PID 复用与沙箱误杀）：
   - `_NET_WM_PID` 存在 → 读 `/proc/<pid>/stat` 的 `starttime`，与首次记录值比对，不一致则拒绝；
   - 校验 `/proc/<pid>/environ` 中的 `DISPLAY` 与当前一致；
   - Flatpak/容器内 PID 无法映射到宿主 PID → 只提供 `XKillClient`（杀 X 连接，应用会因 IO 错误退出）。
6. **系统级豁免**：SHELL、`ming-wm` 自身、输入法、会话代理、锁屏进程永不参与 ping 判定。
7. **挂起/恢复**：收到 `PrepareForSleep(true)` 后清空全部计时器；`PrepareForSleep(false)` 后按 `RESUME_GRACE` 重新开始。
8. **网络/远程显示**（`DISPLAY` 非本地、`ssh -X`）：ping 间隔放宽 3 倍，超时放宽到 36 s。
   远程链路的 RTT 与丢包会让严格计时产生大量误报。

### 7.6 超时后的用户可见行为

1. 超时 + `HUNG_DIALOG_DELAY` → SHELL 显示非模态提示条（不是模态对话框，避免卡死应用阻塞整个桌面）：
   "**「<应用名>」没有响应**　[等待]　[强制关闭]"
2. 提示条出现在 dock 上方，10 秒后自动消失（用户可再次触发：点击 dock 项的角标）。
3. `[强制关闭]` → 先发 `WM_DELETE_WINDOW`，2 秒后仍未退出 → `XKillClient`（若已通过校验，可选"结束进程"）。
4. 全部动作记入会话日志（`~/.local/state/ming/session.log`），字段：时间、XID、PID、应用名、超时时长、用户选择。
5. 同一应用在同一会话中被判定 3 次以上 → SHELL 在设置中心"应用健康"里留一条记录（不做自动处置）。

### 7.7 测试断言

- `T-PING-01`：正常 GTK4 应用 → 60 s 内无超时、无提示条（用假时钟加速断言 100 个周期）。
- `T-PING-02`：`SIGSTOP` 客户端 → 在 `MAP_GRACE + PING_TIMEOUT + HUNG_DIALOG_DELAY` 之后出现提示条；
  `SIGCONT` 后提示条在 1 s 内自动消失。
- `T-PING-03`：未声明 `_NET_WM_PING` 的客户端被 `SIGSTOP` → **永不**出现提示条（断言无 UI 事件）。
- `T-PING-04`：客户端声明了协议但从不回显 → 3 个周期后标记 `ping_unsupported`，**永不**弹窗。
- `T-PING-05`：拖动窗口（WM 持有 grab）10 s 期间客户端被 `SIGSTOP` → grab 结束前不计时、不弹窗。
- `T-PING-06`：挂起/恢复模拟（发 `PrepareForSleep` 信号）→ 恢复后 `RESUME_GRACE` 内无任何超时。
- `T-PING-07`：强制关闭时 `_NET_WM_PID` 指向的进程 `starttime` 不匹配 → 拒绝 kill，返回错误，窗口仍在。
- `T-PING-08`：50 个客户端同时运行 10 分钟 → 在途 ping 数从未超过 `MAX_CONCURRENT_PINGS`，CPU 占用增量 < 0.5%。
- `T-PING-09`：ping 请求在时间上均匀分布（统计任意 100 ms 窗口内的 ping 数 ≤ 2）。

---

## 8. 全屏语义（专章）

### 8.1 定义

`_NET_WM_STATE_FULLSCREEN` 表示"窗口独占一个显示器，且不受任何 strut/装饰约束"。
它**不是**"最大化到 workarea"，两者在几何、层级、装饰、UI 可见性上完全不同，实现必须走两条独立代码路径。

### 8.2 进入全屏的完整序列（顺序不可交换）

1. **记录快照**（进入前）：窗口几何（客户端坐标 + frame extents）、`_NET_WM_DESKTOP`、
   是否 MAXIMIZED_VERT/HORZ、是否 ABOVE/BELOW、所在显示器、原焦点窗口、dock 与顶栏的可见性（含"是否因自动隐藏而不可见"）。
2. 计算目标矩形 = **窗口所在显示器**的完整矩形（`x, y, w, h`），**不扣任何 strut**，**不扣任何 dock**。
3. 若窗口当前是最大化 → 保留 MAXIMIZED 原子（不生效），否则不动。
4. 写 `_NET_FRAME_EXTENTS = 0,0,0,0`（在 resize 之前写，客户端据此重排自己的内容）。
5. `XConfigureWindow` 到目标矩形（先改几何，后改状态原子，避免客户端看到"全屏状态但旧几何"的一帧）。
6. 写 `_NET_WM_STATE` 加入 `_NET_WM_STATE_FULLSCREEN`（整体替换，原子写）。
7. **忽略该窗口相关的全部 strut**：workarea 计算对全屏窗口不生效（`_NET_WORKAREA` 本身**不变**）。
8. **强制隐藏 dock 与顶栏**：`ming-wm` 内部把 dock/顶栏层标记为 `hidden_by_fullscreen`，
   并**通过 D-Bus 通知 SHELL**（`os.ming.Shell1` 的 `DockVisibilityChanged`/内部方法），SHELL 把窗口 unmap 或移到屏幕外。
   使用**引用计数**：多个全屏窗口/多显示器时，计数归零才恢复。
9. **合成器跳过装饰**：该窗口不画阴影、不画圆角裁剪、不做背景模糊、不做窗口动画（进入/退出各允许最多 1 帧过渡）。
   在软件渲染路径下直接走"直接 blit"分支，省掉一次全屏 alpha 混合。
10. 提升到 `FULLSCREEN` 层（在 DOCK 之上），并写 `_NET_WM_ALLOWED_ACTIONS`（移除 RESIZE/MAXIMIZE_*，保留 FULLSCREEN/CLOSE/MINIMIZE）。
11. 若客户端同时请求 `ABOVE`：保留（有些游戏需要），但层级仍以 FULLSCREEN 为准。
12. 设置焦点（若客户端有 `WM_TAKE_FOCUS` 或 `input=True`），并启动 `FULLSCREEN_GRACE = 10 s` 的 ping 静默期。

### 8.3 全屏期间的约束

- **`_NET_WORKAREA` 不变**（它是静态可用区，不是当前视口）。
- **其他窗口**：不 unmap、不改变状态；但不得被 raise 到全屏窗口之上（restack 请求被忽略）。
- **通知**：`_NET_WM_WINDOW_TYPE_NOTIFICATION` 窗口不产生可见像素（SHELL 抑制，进静默队列）。
- **快捷键**：系统级快捷键（锁屏、关机、切工作区）仍然有效——这是安全底线，不允许应用独占键盘。
- **OSD**（音量/亮度）：允许显示（这是用户主动触发的反馈），但只在全屏窗口上方短暂出现，3 秒内消失。
- **多显示器**：全屏只覆盖窗口所在的那一块屏。其他屏正常显示窗口与 dock。v1 **不支持**
  `_NET_WM_FULLSCREEN_MONITORS`（跨多屏全屏）；收到该请求时忽略并记日志。
- **显示器热插拔**：全屏期间分辨率/拓扑变化 → 重新计算目标矩形并 resize，保持全屏状态。
- **dock 自动隐藏策略**：全屏期间一律隐藏，与用户设置无关（即使用户设了"永不隐藏"）。

### 8.4 退出全屏的完整序列（顺序不可交换）

1. 从 `_NET_WM_STATE` 移除 `FULLSCREEN`（原子替换写）。
2. 恢复 `_NET_FRAME_EXTENTS` 到快照值（**必须在 resize 之前**，否则客户端会按 0 边框重排一次再重排回来，产生可见跳动）。
3. 恢复几何到快照值（含原显示器、原 frame 位置）。
4. 恢复 `_NET_WM_DESKTOP`、`MAXIMIZED_*`、`ABOVE`/`BELOW` 的**生效状态**（最大化窗口要重新按 workarea 计算几何）。
5. 恢复 `_NET_WM_ALLOWED_ACTIONS` 到快照集合。
6. 恢复层级到 `NORMAL`（或快照层级）。
7. dock/顶栏引用计数减 1；归零时**按用户配置**恢复可见性（自动隐藏的仍然隐藏，常显的恢复显示），
   并重算 strut → `_NET_WORKAREA`。
8. 恢复合成器装饰（阴影/圆角/模糊按当前主题策略）。
9. 恢复焦点到快照窗口（若该窗口仍存在），并清除 `FULLSCREEN_GRACE` 计时。

### 8.5 边界条件

- **重复进入**：幂等，不重复入栈快照（第二次进入不得覆盖第一次的快照——否则退出后回不到原始几何）。
- **全屏 + 最小化**：允许；最小化时退出全屏的**视觉**效果（dock 恢复）但不丢快照，恢复窗口时重新进入全屏。
  **选择**：最小化时保持 FULLSCREEN 状态原子，dock 保持隐藏（避免"最小化→dock 出现→恢复→dock 又消失"的闪烁）。
- **全屏 + 工作区切换**：切走时窗口 unmap（仍是全屏状态），dock 恢复显示（因为当前工作区没有全屏窗口）；
  切回时 dock 再次隐藏。引用计数必须按"当前工作区可见的全屏窗口数"计算，而不是全局窗口数。
- **全屏窗口被销毁**：直接走退出序列的 7–9 步（不恢复几何）。
- **客户端在 map 前就设 FULLSCREEN**：首次 map 直接以全屏几何出现，不得先按普通尺寸闪一帧。
- **全屏 + `_NET_SHOWING_DESKTOP`**：`ShowDesktop()` 返回 `os.ming.Error.Busy`（见 2.9）。
- **嵌套全屏**（两个窗口都全屏，不同显示器）：允许，各自独占自己的显示器，dock 引用计数为 2。
- **软件渲染下**：全屏窗口走"直接扫描输出"路径；若窗口是 ARGB 且不透明，跳过 alpha 混合（用 `_NET_WM_OPAQUE_REGION` 或像素格式判断）。

### 8.6 测试断言

- `T-FS-01`：进入全屏 → 几何 == 显示器矩形（误差 0），`_NET_FRAME_EXTENTS == 0,0,0,0`。
- `T-FS-02`：进入全屏 → dock 与顶栏不可见（`IsUnmapped` 或几何在屏外），`DockVisibilityChanged(false)` 已发出。
- `T-FS-03`：进入全屏 → `_NET_WORKAREA` 与进入前逐字节相同。
- `T-FS-04`：进入全屏 → 合成输出中该窗口四角无阴影、无圆角（像素快照断言）。
- `T-FS-05`：退出全屏 → 几何、frame extents、`_NET_WM_DESKTOP`、`ALLOWED_ACTIONS` 全部恢复到快照值（逐字段相等）。
- `T-FS-06`：退出全屏 → dock 按用户配置恢复（自动隐藏配置下仍隐藏，常显配置下可见）。
- `T-FS-07`：连续进入/退出 20 次 → 最终几何与初始几何完全一致（无累积漂移）。
- `T-FS-08`：全屏窗口 A 在屏 1、全屏窗口 B 在屏 2 → dock 在屏 1 隐藏、屏 2 可见；关闭 A 后屏 1 的 dock 恢复。
- `T-FS-09`：全屏窗口最小化 → dock 仍隐藏；恢复 → 仍是全屏且 dock 隐藏。
- `T-FS-10`：全屏期间切工作区再切回 → 状态与 dock 可见性正确（无残留隐藏）。
- `T-FS-11`：map 前设 FULLSCREEN → 首帧即为全屏几何（帧计数器断言无中间帧）。
- `T-FS-12`：全屏期间有通知到达 → 无可见像素、无焦点变化、无几何变化。
- `T-FS-13`：全屏期间分辨率从 1920×1080 变为 1280×720 → 窗口随之 resize，仍全屏。
- `T-FS-14`：全屏窗口销毁 → dock 在 300 ms 内恢复，workarea 正确。

---

## 9. 多显示器与工作区

### 9.1 显示器模型

- 数据源：`RandR 1.5`（`RRGetMonitors`），回退到 `Xinerama`，再回退到单一 `screen`。
- 每个显示器有 `(name, x, y, w, h, primary)`；坐标是**屏幕绝对坐标**，可为负（副屏在左/上）。
- 必须监听 `RRScreenChangeNotify` / `RRNotify`，拓扑变化后 200 ms 内完成 workarea 重算与窗口约束修正。

### 9.2 工作区模型（本项目决策）

- 工作区是**全局**的（跨所有显示器），不是每屏独立工作区（per-monitor workspaces）。
  理由：小白用户在多屏下无法理解"每屏一套工作区"；且 2 GB 机器通常单屏。此决策记录为 ADR-04。
- 切工作区时，所有显示器一起切换。
- 窗口的 `_NET_WM_DESKTOP` 是全局索引。

### 9.3 strut 与多显示器（关键风险区）

- `_NET_WM_STRUT_PARTIAL` 的 4 个 start/end 是**屏幕绝对坐标**。
- 副屏在左（x 为负）时，`bottom_start_x` 可能为负 → CARDINAL 无法表达。
  **本项目规定**：屏幕原点固定为 `(0,0)`（即最左上显示器的左上角），所有坐标平移使最小 x/y 为 0。
  这是 X11 的常规做法（X screen 本身从 0,0 开始），但必须在启动时校验并记录。
- 计算 workarea 时：对每条边，收集所有与主显示器矩形相交的 strut，取 max。

### 9.4 测试断言

- `T-MON-01`：单显示器 1024×768 → workarea 计算与 v0 一致（回归基线快照）。
- `T-MON-02`：双屏并排（1920+1920）→ dock 在主屏底部时副屏 workarea 不受影响。
- `T-MON-03`：副屏在左（x 从 -1920 到 -1）→ 屏幕原点归一化后无负值属性，workarea 正确。
- `T-MON-04`：热插拔显示器 → 200 ms 内 workarea 更新，窗口不越界（完全在屏外的窗口被移入）。
- `T-MON-05`：拔掉承载窗口的显示器 → 窗口迁移到主屏并可见。
- `T-MON-06`：分辨率变化 → 最大化窗口重新适配，非最大化窗口保持尺寸但被约束在屏内。

---

## 10. 决策记录（ADR）

### ADR-01：dock 用 `_NET_WM_WINDOW_TYPE_DOCK` + `_NET_WM_STRUT_PARTIAL`，而不是合成器内部自绘层

- **决策**：dock 与顶栏是 `ming-shell` 拥有的**真实 X11 managed 窗口**，类型 DOCK，自述 `_NET_WM_STRUT_PARTIAL`。
- **理由**：
  1. `_NET_WORKAREA` 是遗留 X11 客户端（Java/AWT、Electron 的 X11 路径、老 Qt）判断可用区域的**唯一**通道。
     合成器内部层对它们不可见 → 最大化窗口会被 dock 遮挡，这是"看得见的 bug"。
  2. `gtk4-layer-shell` 只支持 Wayland，在 X11 上是 no-op；GTK4 没有 X11 的 layer-shell 等价物。
     若走自绘层，dock 就得放弃 GTK4 的布局/动画/无障碍能力，自己用 xcb 画，成本与风险都高。
  3. 崩溃隔离：dock 是独立进程（SHELL）的窗口，dock 崩溃不会拖垮 WM/合成器。
- **代价**：dock 的显示/隐藏必须与 strut 严格同步（漏写 strut 就留白，忘清 strut 就少 64 px）。
  → 用**单一代码路径**生成 strut（由几何派生，不允许手写常量），并在 SHELL 的每个可见性变化处调用。
- **被否决的方案**：合成器内抽象层（丢失 workarea 正确性、失去 GTK4）；GTK4 `GtkWindow` + 手动 `XChangeProperty` 无类型（pager 会把它当普通窗口）。

### ADR-02：CSD 优先，SSD 仅用于无 CSD 能力的客户端

- **决策**：若客户端设置了 `_GTK_FRAME_EXTENTS` 或 `_MOTIF_WM_HINTS(decorations=0)`，WM 不加服务端装饰，
  `_NET_FRAME_EXTENTS = 0`；否则加 SSD（标题栏 + 边框）。
- **理由**：GTK4 + libadwaita 全部是 CSD；强行加 SSD 会出现"双标题栏"。遗留 X11 应用需要 SSD 才能被拖动/关闭。
- **代价**：`SHADE` 只对 SSD 生效（见 3.5），必须在 `_NET_WM_ALLOWED_ACTIONS` 里如实反映。

### ADR-03：壁纸由合成器绘制，DESKTOP 窗口按需创建

- **决策**：默认无 DESKTOP 窗口；开启"桌面图标"后由 SHELL 创建一个。
- **理由**：省一个全屏 ARGB 窗口（约 8 MB 显存 + 每次全屏重绘的混合开销），对 2 GB 地板机器有实际意义。
- **代价**：若第三方文件管理器创建自己的 DESKTOP 窗口，可能出现两层桌面；处理方式是检测到外部 DESKTOP 窗口时
  自动关闭内置壁纸绘制并提示用户（一次，不重复弹）。

### ADR-04：工作区全局，`_NET_WORKAREA` 只描述主显示器

- **决策**：工作区跨屏统一；`_NET_WORKAREA` 填主显示器扣除 strut 后的矩形。
- **理由**：per-monitor 工作区对目标用户不可理解；`_NET_WORKAREA` 无多屏表达能力，强行拆分只会让客户端算错。
- **代价**：副屏上的最大化由 WM 内部按副屏矩形计算，第三方客户端若自己读 `_NET_WORKAREA` 做最大化会算到主屏尺寸——
  但这在 X11 上是普遍现象，不是本项目的回归。

### ADR-05：`_NET_WORKAREA` 不由 SHELL 写，所有 root 属性归 WM 独占

- **决策**：见第 1 章"唯一写入者原则"。
- **理由**：双写必然竞争；在低配机器上表现为"偶发 workarea 错误"，几乎无法复现。
- **代价**：SHELL 需要 WM 的 D-Bus 内部接口来改工作区名/数量（已在 `ming-desktop-dbus-api.md` 定义）。

---

## 11. 测试验收映射

| 测试文件 | 覆盖断言 | 环境 |
|---|---|---|
| `tests/test_de_ewmh_root.py` | `T-SUP-01` … `T-SUP-37` | Xvfb 1024×768，单屏 |
| `tests/test_de_ewmh_state.py` | `T-STA-01` … `T-STA-36` | Xvfb + 一个 GTK4 测试程序 + 一个裸 xcb 测试程序 |
| `tests/test_de_ewmh_types.py` | `T-TYP-01` … `T-TYP-19` | Xvfb |
| `tests/test_de_ewmh_geometry.py` | `T-GEO-01` … `T-GEO-40` | Xvfb + Xvfb 多屏（`-screen 0` + `-screen 1` 或 Xephyr） |
| `tests/test_de_icccm.py` | `T-ICC-01` … `T-ICC-27` | Xvfb |
| `tests/test_de_ping.py` | `T-PING-01` … `T-PING-09` | Xvfb + 假时钟注入 |
| `tests/test_de_fullscreen.py` | `T-FS-01` … `T-FS-14` | Xvfb + 像素快照 |
| `tests/test_de_multimonitor.py` | `T-MON-01` … `T-MON-06` | Xephyr 双屏 / RandR 模拟 |

**准入门槛**：全部断言通过 + 在 2 GB 虚拟机上 `ming-wm` 空载 RSS ≤ 40 MB、空闲 CPU ≤ 1%。
任一条不满足，Ming Desktop 1.0 不得进入 Beta。

---

## 12. 附录 A：属性类型与原子清单

| 属性 | 类型 | format | 目标窗口 |
|---|---|---|---|
| `_NET_SUPPORTED` | ATOM[] | 32 | root |
| `_NET_CLIENT_LIST` | WINDOW[] | 32 | root |
| `_NET_CLIENT_LIST_STACKING` | WINDOW[] | 32 | root |
| `_NET_ACTIVE_WINDOW` | WINDOW | 32 | root |
| `_NET_NUMBER_OF_DESKTOPS` | CARDINAL | 32 | root |
| `_NET_CURRENT_DESKTOP` | CARDINAL | 32 | root |
| `_NET_DESKTOP_NAMES` | UTF8_STRING[] | 8 | root |
| `_NET_WORKAREA` | CARDINAL[4N] | 32 | root |
| `_NET_SHOWING_DESKTOP` | CARDINAL | 32 | root |
| `_NET_SUPPORTING_WM_CHECK` | WINDOW | 32 | root + check 窗口 |
| `_NET_WM_STATE` | ATOM[] | 32 | client |
| `_NET_WM_WINDOW_TYPE` | ATOM[] | 32 | client |
| `_NET_WM_STRUT` | CARDINAL[4] | 32 | client (dock) |
| `_NET_WM_STRUT_PARTIAL` | CARDINAL[12] | 32 | client (dock) |
| `_NET_FRAME_EXTENTS` | CARDINAL[4] | 32 | client |
| `_NET_WM_DESKTOP` | CARDINAL | 32 | client |
| `_NET_WM_ALLOWED_ACTIONS` | ATOM[] | 32 | client |
| `_NET_WM_PID` | CARDINAL | 32 | client |
| `_NET_WM_ICON` | CARDINAL[] | 32 | client |
| `_NET_WM_USER_TIME` | CARDINAL | 32 | client |
| `_NET_WM_USER_TIME_WINDOW` | WINDOW | 32 | client |
| `_NET_WM_NAME` | UTF8_STRING | 8 | client |
| `_NET_WM_ICON_NAME` | UTF8_STRING | 8 | client |
| `_NET_WM_OPAQUE_REGION` | CARDINAL[4n] | 32 | client（可选，用于跳过 alpha 混合） |
| `WM_PROTOCOLS` | ATOM[] | 32 | client |
| `WM_NORMAL_HINTS` | WM_SIZE_HINTS | 32 | client |
| `WM_HINTS` | WM_HINTS | 32 | client |
| `WM_CLASS` | STRING pair | 8 | client |
| `WM_STATE` | WM_STATE | 32 | client |
| `WM_TRANSIENT_FOR` | WINDOW | 32 | client |
| `WM_NAME` | STRING/COMPOUND_TEXT | 8 | client |
| `_GTK_FRAME_EXTENTS` | CARDINAL[4] | 32 | client（GTK 私有，只读） |
| `_MOTIF_WM_HINTS` | MOTIF_WM_HINTS | 32 | client（只读，判断是否需要 SSD） |

## 13. 附录 B：ClientMessage 速查

| message_type | 方向 | data[0] | data[1] | data[2] | data[3] | data[4] |
|---|---|---|---|---|---|---|
| `_NET_WM_STATE` | client → root | action(0/1/2) | atom1 | atom2 | source | timestamp |
| `_NET_ACTIVE_WINDOW` | client → root | timestamp | source | 0 | 0 | 0 |
| `_NET_CLOSE_WINDOW` | client → root | timestamp | source | 0 | 0 | 0 |
| `_NET_MOVERESIZE_WINDOW` | client → root | gravity\|flags | x | y | w | h |
| `_NET_RESTACK_WINDOW` | client → root | source | sibling | detail | 0 | 0 |
| `_NET_WM_DESKTOP` | client → root | desktop | source | 0 | 0 | 0 |
| `_NET_CURRENT_DESKTOP` | client → root | desktop | timestamp | 0 | 0 | 0 |
| `_NET_REQUEST_FRAME_EXTENTS` | client → root | source | 0 | 0 | 0 | 0 |
| `_NET_SHOWING_DESKTOP` | client → root | 0/1 | 0 | 0 | 0 | 0 |
| `WM_PROTOCOLS` / `_NET_WM_PING` | wm → client | timestamp | `_NET_WM_PING` | client window | 0 | 0 |
| `WM_PROTOCOLS` / `_NET_WM_PING` | client → root | timestamp | `_NET_WM_PING` | client window | 0 | 0 |
| `WM_PROTOCOLS` / `WM_DELETE_WINDOW` | wm → client | timestamp | `WM_DELETE_WINDOW` | 0 | 0 | 0 |
| `WM_PROTOCOLS` / `WM_TAKE_FOCUS` | wm → client | timestamp | `WM_TAKE_FOCUS` | 0 | 0 | 0 |

---

**冻结声明**：本文件为冻结契约。任何语义变更、新增支持属性、或修改上述任一测试断言的期望值，
必须提交提案并经三方签署；实现方不得以"更好的行为"为由自行偏离。
