# D3 降级路径的"右上角应用按钮" —— 方案评估与决策

> **状态**：已决策（选方案 (c)，带明确的残留风险声明）
> **契约**：`docs/design/ming-desktop-ipc-summary.md` §4.1 D3、§4.2 规则 1/3
> **任务**：DE-MING-2650 P0（降级矩阵 D1–D4 的最后一个 P0）第 5 步
> **日期**：2026-10-26
> **作者**：ming-session（会话总管）

---

## 契约原文（§4.1 D3）

| 编号 | 故障 | 检测方式 | 降级行为 | 用户可见 |
|---|---|---|---|---|
| **D3** | `ming-shell` 起不来 | `Shell1.Ready` 5s 超时 | 重试一次 → 仍失败则**无 dock/顶栏**运行；快捷键 Win 键仍能打开启动器吗？——**不能**，改为在桌面右上角常驻一个"应用"按钮 | "桌面组件未启动，可点右上角按钮打开应用" |

## 为什么这个按钮是个难题

按钮是 GUI，而 **D3 的触发条件正是"GUI 外壳起不来"**。契约 §4.2 规则 3 又要求
"降级必须可见（一次性用户可见提示）"。于是形成自举悖论：
**最需要提示的那一刻，恰恰没有提示器。**

---

## 三种方案

### (a) session 自己用已有的 X 连接画一个 override-redirect 小窗口（无 GTK）

session **已经有** X 连接（`session-idle-x11.c` 为 DPMS / 空闲检测建的），
技术上可以直接 `xcb_create_window` 一个 override-redirect 窗口 + 矩形背景。

**代价与风险**：

1. **画不出文字。** 窗口上要写"应用"两个字。session 的构建定义里
   **没有 freetype / fontconfig**（`grep -c freetype desktop/session/meson.build` = 0），
   而 ming-wm 为了画标题栏专门引入了这两个依赖（`titlebar-text.c`，867 行）。
   要在 session 里画中文，等于把 wm 的整条字形管线（FreeType + fontconfig +
   XRender glyphset + UTF-8 解码 + 宽度截断）复制一份进会话 leader。
   这是**在一个"保命进程"里塞进最容易崩的一类代码**（字体缺失/字形缓存/
   XRender 版本差异都在这条路径上），与规则 1「桌面永远可用」直接冲突。
2. **没有图标就没有"应用"语义。** 一个纯色方块 + 两个汉字，用户不会知道
   点它能打开应用；而画图标需要 PNG 解码（libpng）或 XRender 缩放，
   session 一个都没有。
3. **点击之后仍然要启动应用。** 启动应用要读 `.desktop` 文件、解析 `Exec`
   字段码、fork/exec。session 里有 `session-autostart.c` 的解析器**可以复用**，
   但"点哪个应用"必须先有一个列表 —— 那是一个下拉菜单（更多 GUI）。
   一个"点了只会弹一个空白框"的按钮比没有按钮更糟（用户会以为系统彻底坏了）。
4. **新增的面积全在灾难路径上。** 这段代码平时不执行，只在 shell 起不来时跑。
   按本仓已有的教训（`--replace` 解析了却从未被读取），**平时不执行的代码
   最容易腐坏**。而它一旦腐坏，用户看到的是"黑屏 + 一个点不动的方块"。

### (b) 独立小二进制 `ming-fallback-launcher`（几个 GTK 窗口）

session 在 D3 时 fork/exec 这个二进制。

**代价与风险**：

1. **它依赖 GTK4。** 镜像里确实有 GTK4 4.14.5（已实测），但 **D3 的场景是
   "GTK 程序起不来"**（`Shell1.Ready` 5s 超时）。用另一个 GTK 程序去兜底
   一个 GTK 程序失败的情形，是在赌"这次失败是 shell 自己的 bug，不是 GTK 栈的问题"。
   这个赌注经常输：缺 `XDG_RUNTIME_DIR`、GTK 主题损坏、fontconfig 缓存坏、
   `DISPLAY` 竞态 —— 每一条都会同时打掉 shell 和 fallback。
2. **它需要自己知道怎么启动应用**：读 `.desktop`（XDG data dirs 扫描）、
   解析 `Exec`、处理 `TryExec`/`Hidden`/`OnlyShowIn`。这套逻辑
   `session-autostart.c` 有，但它是 session 的内部模块，不做成共享库就没法复用；
   做成共享库则是本任务范围（`desktop/session/` + `desktop/wm/`）之外的改动。
3. **多一个二进制要打包、要签名、要进 ISO。** 契约的组件清单（§1 一图流）
   里没有它，加进去要改 `docs/design/`、`modules/` 安装脚本、release gate 的
   组件白名单 —— 全部超出"只改 `desktop/session/` 与 `desktop/wm/`"的边界。
4. **窗口层级问题。** 它是普通 GTK 窗口 → 会被 WM 管（加框、占任务栏）。
   "常驻右上角"要求 override-redirect 或 `_NET_WM_WINDOW_TYPE_DOCK`，
   而 D3 场景下 WM 可能是 D1 的 minimal 模式（不认 DOCK 类型、不做 strut）——
   两个降级态叠加时的行为无人验证过。

### (c) 暂不实现 GUI，只写进 `degraded.json` 并在文档说明"待 M3 shell 提供 fallback 路径"

session 把降级状态（含契约文案）如实写进机器可读文件，显示责任交给 UI 层。

**代价**：

- **当前 shell 崩溃后用户没有任何启动应用入口。** 这是必须明说的残留风险（见下）。

---

## 决策：(c)

### 理由

1. **分工与契约一致。** §4.2 规则 3 的原话是"任何降级都要有**一次性用户可见提示
   （通知或顶栏图标）**"—— 通知与顶栏**都住在 ming-shell 里**。契约自己把
   "显示"的责任放在 shell 侧。session 的职责是"降级决策"与"如实记录"
   （§1 一图流：session 的职责是"启动顺序编排、崩溃重启、降级决策"）。
   本方案正是按契约的职责边界切的。
2. **"可见"在本轮有了可执行的载体。** 不是"什么都没做"：
   `$XDG_RUNTIME_DIR/ming/degraded.json` 是原子写的、0600 的、机器可读的，
   且**逐字**带着契约 §4.1 "用户可见"一列的文案（`message` 字段）：
   ```json
   {"components":{"shell":{"level":"nobar","since":1729980000,
     "message":"桌面组件未启动，可点右上角按钮打开应用",
     "reason":"D3 no-dock-topbar: ming-shell did not become ready"}}}
   ```
   M3/M5 的 shell 或 settings 启动时读一次就能显示，**不必理解 D1/D3 的区别**，
   也不会三个 UI 各自措辞漂移。
3. **不把最脆的代码放进保命进程。** 方案 (a) 要在会话 leader 里塞字体管线，
   方案 (b) 要赌"GTK 这次没坏"。两者都与 §4.2 规则 1「桌面永远可用」相冲突 ——
   规则 1 的含义是"任何单组件崩溃不得导致无法启动应用"，而不是
   "session 必须自己会画 GUI"。
4. **M3 才是正确的落地时机。** 契约把 dock/桌面/OSD/通知排到 M3 第 2–5 步
   （`desktop/shell/ming_shell/dock.py` 的状态注释写明）。shell 侧那时会有
   真正的 `.desktop` 索引与启动路径 —— fallback 按钮复用它们只要几十行。
   现在实现等于把 M3 的活提前做一遍，还得在 M3 再删一遍。
5. **可逆且不阻塞。** `degraded.json` 的格式已经冻结并有 33 条单测覆盖；
   M3 实现按钮时**不需要改 session**（session 已经在提供 level + message + reason）。

### 已在 session 侧做实的部分（本方案的"可见"落地）

| 契约要求 | 本任务的实现 | 验证 |
|---|---|---|
| 降级必须可见（规则 3） | `degraded.json` 原子写 + 契约文案逐字进 `message` | `test-degrade.c`：`test_json_serialize_single_component`（逐字节）、`test_degrade_contract_messages_verbatim` |
| 降级必须可恢复（规则 4） | `retry_at` = now+60s，到期自动重试；`RestartComponent` 无条件清降级 | `test_degrade_retry_due_boundary`、`test_degrade_force_retry_bypasses_all_gates` |
| D3 的判定 | `Shell1.Ready` 5s 超时 → 重试一次 → `mark_degraded(COMP_SHELL, DEGRADE_SHELL_NOBAR)` | `test-launch.c` 既有 + `main.c` 的 `launch_component` |
| D3 的等级 | `DEGRADE_LEVEL_NOBAR` → `"nobar"` | `test_degrade_level_names` |

---

## ⚠️ 残留风险（必须写清，不得省略）

> **当前状态下，`ming-shell` 崩溃或起不来时，用户没有任何启动应用的入口。**

具体后果，按场景：

1. **`ming-shell` 起不来（D3）**：无 dock、无顶栏、**无启动器**。
   - 为什么没有 Win 键启动器：契约 §5.2 的链路是
     「Win → `ming-wm` 的 grab 表命中 → `Shell1.ToggleLauncher()`」——
     **它依赖 shell**。实测 `grep -c xcb_grab_key desktop/wm/src/wm.c` = **0**，
     即 WM 目前**根本没有**按键 grab 表，这条链路在本任务之前就没接上；
     即使接上了，`ToggleLauncher` 的目标也是崩掉的 shell。
   - 为什么没有桌面图标：桌面层（`_NET_WM_WINDOW_TYPE_DESKTOP` 窗口）也在
     shell 里，M3 第 2–5 步才实现（`dock.py` 状态：skeleton）。
   - **实际可用性**：如果用户此刻已经有终端窗口开着（比如开机自动启动的），
     还能靠它启动应用；否则只能 `Ctrl+Alt+F2` 切 TTY 手动跑程序，
     或 `Session1.RestartComponent("shell")`（需要一个能调 IPC 的客户端）。
2. **`ming-shell` 运行中崩溃（D4）**：本任务实现了 ≤1s 重启 + 300ms 内恢复，
   用户看到"短暂闪一下"。这条路径**不**留上述空洞（shell 会自己回来）。
   但如果 shell 是**持续崩溃**（起不来），就退化成 D3 的空洞。
3. **两个降级态叠加（D1 + D3）**：wm 跑在 minimal 模式且 shell 起不来。
   此时桌面只有"能 map/raise/close 的窗口" —— 能看见、能关，但没有任何
   启动新应用的入口。这是本任务之后**最严重的可用性缺口**。

**为什么接受这个风险**：契约 §4.1 D3 的原文本身就把"右上角按钮"作为
shell 起不来时的补救，而按钮的实现被排在 M3（shell 侧）。本任务的范围
（`desktop/session/` + `desktop/wm/`）内做不出一个"不依赖 shell、也不依赖 GTK"
的启动入口 —— 上面 (a)(b) 的分析说明了强行做的代价高于收益。

**M3 落地清单（留给下一步，不在本任务内）**：

- [ ] `ming-shell` 启动时读 `$XDG_RUNTIME_DIR/ming/degraded.json`：
      - `components.shell` 存在 → 显示自己的降级提示（或直接认为自己是"刚恢复的"）
      - `components.wm.level == "minimal"` → 顶栏显示"桌面效果已简化"图标
- [ ] `ming-shell` 提供 `--fallback-launcher` 模式：只有右上角一个"应用"按钮
      + 应用列表下拉（复用 dock 的 `.desktop` 索引）
- [ ] `ming-session` 在 D3 时用 `--fallback-launcher` 参数拉起 shell
      （`respawn_args_for()` 加一条分支；session 侧改动 < 10 行）
- [ ] WM 补 `xcb_grab_key` 表（契约 §5.2 的 Win 键），且 grab 命中后
      **先探测 `Shell1` 名字是否存在**，不存在则启动 `--fallback-launcher`

---

## 附：为什么"只记录不显示"不等于"静默降级"（对规则 3 的辨析）

规则 3 的原文是「**不允许静默降级**」。本方案下 session **不静默**：
它写了一个 0600 的、带契约文案的、原子写的文件，并在 `session.log` 里留了
`event=degrade` / `event=degrade-file` / `event=degraded-retry` 三类结构化事件。
"静默"指的是"系统内部状态变了而外部无从得知"；本方案的状态是**可读的**，
只是**读取方（UI）尚未实现**。这是"UI 未实现"，不是"session 隐瞒"。

这一点在 M3 验收时必须被追问，因此它写在这里而不是散在代码注释里。
