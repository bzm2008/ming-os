# Ming Desktop 1.0 — IPC 全景图（一页纸）

> **状态：冻结契约 v1.0**
> 本文件是 `ming-desktop-ewmh-matrix.md`、`ming-desktop-dbus-api.md`、`ming-desktop-config-schema.md` 的**索引层**：
> 一屏之内看清"谁提供什么、谁消费、按什么顺序起来、坏了怎么办"。
> 细节以三份主文档为准；本文件与主文档冲突时以主文档为准，并须立即修正本文件。

---

## 1. 组件边界（一图流）

```
                        ┌──────────────────────────────────────────┐
                        │  greetd  (system)                        │
                        │  拉起 ming-greeter (GTK4, 无 X 会话依赖)  │
                        └───────────────────┬──────────────────────┘
                                            │ PAM 认证成功 → 启动会话
                                            ▼
     ┌──────────────────────────────────────────────────────────────────────────┐
     │  ming-session  (session leader, systemd --user target 驱动)               │
     │  · 建 session bus、建 ~/.config/ming 与 ~/.local/state/ming               │
     │  · 启动顺序编排、崩溃重启、降级决策                                        │
     │  · 持有：os.ming.Session1                                                 │
     │  · 写：session.json                                                       │
     └───┬──────────────┬───────────────┬───────────────┬──────────────┬────────┘
         │ 1            │ 2             │ 3             │ 4            │ 5
         ▼              ▼               ▼               ▼              ▼
  ┌────────────┐ ┌────────────┐ ┌─────────────┐ ┌────────────┐ ┌──────────────┐
  │  ming-wm   │ │ ming-shell │ │ming-settings│ │ ming-store │ │ ming-updated │
  │ C11 + xcb  │ │  GTK4      │ │  (无 UI)    │ │  GTK4+后端 │ │  (system)    │
  │ WM+合成器  │ │ 外壳       │ │             │ │            │ │  A/B OTA     │
  ├────────────┤ ├────────────┤ ├─────────────┤ ├────────────┤ ├──────────────┤
  │ 提供：      │ │ 提供：      │ │ 提供：       │ │ 提供：      │ │ 提供：        │
  │ · X11 属性  │ │ · Shell1   │ │ · Settings1 │ │ · Store1   │ │ · Update1    │
  │   (全部     │ │ · Notif.   │ │             │ │            │ │  (经 socket  │
  │   _NET_*)   │ │ · ScreenSaver│ │           │ │            │ │   代理到会话) │
  │ · _Reload   │ │ · OSD/dock │ │             │ │            │ │              │
  │   Keybindings│ │ · 锁屏层   │ │             │ │            │ │              │
  │ 消费：      │ │ 消费：      │ │ 消费：       │ │ 消费：      │ │ 消费：        │
  │ · 无（最底层）│ │ · Settings1│ │ · 文件(唯一 │ │ · Store1   │ │ · 无          │
  │            │ │ · Session1 │ │   写入者)   │ │ · Settings1│ │              │
  │            │ │ · Update1  │ │ · 各组件读   │ │ · Notif.   │ │              │
  └─────┬──────┘ └─────┬──────┘ └──────┬──────┘ └─────┬──────┘ └──────┬───────┘
        │ X11           │ D-Bus          │ D-Bus         │ D-Bus         │ Unix socket
        ▼               ▼                ▼               ▼               ▼
  ┌──────────────────────────────────────────────────────────────────────────┐
  │ 普通应用（GTK4 自研 / 遗留 X11 / Flatpak）                                 │
  │ 消费：X11 属性、Notifications、ScreenSaver、Settings1、Shell1(OSD)         │
  └──────────────────────────────────────────────────────────────────────────┘
```

**一句话边界**：

| 组件 | 一句话职责 | 绝对不做 |
|---|---|---|
| `ming-wm` | 管窗口、管叠放、管焦点、**独占**写所有 root 上的 `_NET_*` | 不画 UI、不读配置文件（只 bootstrap 读一次）、不调 D-Bus 业务接口 |
| `ming-shell` | 画一切"用户看得见的桌面壳"（顶栏/dock/启动器/OSD/通知/锁屏） | 不写 root 上的 `_NET_*`、不直接读写配置文件 |
| `ming-settings` | 配置的**唯一**读写者与校验者 | 不画 UI（UI 是同名的 `ming-settings` GTK 前端，另进程） |
| `ming-store` | 应用安装/卸载/搜索 | 不碰窗口、不碰设置文件（走 Settings1） |
| `ming-updated` | A/B OTA 状态机与槽位写入 | 不画 UI（UI 在设置中心的"更新"页） |
| `ming-session` | 启动顺序、崩溃恢复、会话终止、锁屏/休眠编排 | 不做窗口管理、不做配置校验 |

---

## 2. 接口提供 / 消费矩阵

行 = 提供者，列 = 消费者。`●` = 有调用；`○` = 只订阅信号。

| 提供者 ＼ 消费者 | shell | settings | store | session | wm | 普通应用 | greeter |
|---|---|---|---|---|---|---|---|
| **`Shell1`** | — | ● | ● | ● | ● | ●（仅 `ShowOSD`） | ● |
| **`Session1`** | ● | ● | ● | — | ●（`RestartComponent("wm")` 反向） | ○ | — |
| **`Settings1`** | ●○ | ●○ | ●○ | ●○ | ●（bootstrap） | ●○ | — |
| **`Store1`** | ● | ● | — | ● | — | ○ | — |
| **`Update1`** | ●○ | ●○ | — | ● | — | — | — |
| **`Notifications`** | —（自身实现） | ● | ● | ● | — | ● | — |
| **`ScreenSaver`** | —（自身实现） | ● | — | ● | — | ● | — |
| **`login1`**（只读） | ○ | ● | — | ● | — | — | — |
| **X11 属性** | ●（读 `_NET_*`、写自己的 strut） | ●（读 workarea） | — | — | —（自身实现） | ●（读） | — |

**反向依赖（易被忽略，必须明确）**：

- `ming-wm → Shell1`：全屏计数变化、应用无响应、窗口请求注意。这是 WM 唯一对外部组件的业务调用，且**必须是异步 fire-and-forget**
  （SHELL 挂了不能拖住 WM）。
- `ming-wm → Settings1`：只在启动时读一次（bootstrap），之后订阅 `Changed` 里的 `desktop.*` / `appearance.titlebar_height`。
- `ming-shell → Session1`：关机/重启/注销/挂起全部走它，**不**直接调 `loginctl`。
- `ming-shell → Update1`：读状态、显示"更新就绪"角标。

---

## 3. 启动顺序（硬约束，冻结）

```
t=0ms    greetd 认证成功 → 启动 ming-session
t≈10ms   ming-session:
           1. 建 session bus（dbus-daemon --session）
           2. 建目录、读 session.json（若 restore_apps）
           3. 启动 ming-settings（后端）           ← 必须最先，其余组件要读配置
           4. 等待 Settings1.Ready == true（上限 3s；超时→用默认值继续，记 warning）
t≈120ms  5. 启动 ming-wm（--replace 若已有）
           6. 等待 _NET_SUPPORTING_WM_CHECK 有效（上限 2s；超时→重试一次，再失败→降级 D1）
t≈350ms  7. 启动 ming-shell
           8. 等待 Shell1.Ready（上限 5s；超时→降级 D3）
t≈500ms  9. 启动 ming-store、ming-updated（可并行）
          10. 注册通知守护名 org.freedesktop.Notifications
          11. 启动输入法（fcitx5）、音频会话、电源/亮度守护
t≈800ms 12. OOBE 检查（oobe.completed == false → 拉起 OOBE，独占前台）
          13. 会话恢复（按 session.json 渐进恢复窗口，不抢焦点）
          14. 启动 session.startup_apps
t≈1.5s   15. 启动完成，ming-session 进入监督循环（10s 周期，仅检查存活，不做业务）
```

**顺序不可交换的理由**：

| 顺序 | 理由 |
|---|---|
| `ming-settings` 先于一切 | 其余组件都要读配置；settings 后起会导致"先用默认值启动再改"，视觉跳变 |
| `ming-wm` 先于 `ming-shell` | SHELL 需要 EWMH 属性（`_NET_WORKAREA`、`_NET_SUPPORTED`）才能正确建 dock 与顶栏 |
| `ming-shell` 先于应用恢复 | 恢复窗口时要写 strut、要算 workarea；dock 不存在时最大化几何会算错 |
| 通知守护最后注册 | 避免在桌面就绪前弹出一堆启动期通知 |
| OOBE 在会话恢复**之前** | 首次开机不该恢复任何窗口（也没有 `session.json`），且 OOBE 必须独占前台 |

**并行允许**：`ming-store`、`ming-updated`、输入法、音频守护之间无依赖，可并行；但都必须在 `ming-shell` 之后。

---

## 4. 失败与降级

### 4.1 降级矩阵

| 编号 | 故障 | 检测方式 | 降级行为 | 用户可见 |
|---|---|---|---|---|
| **D1** | `ming-wm` 起不来 | 启动 2s 内 `_NET_SUPPORTING_WM_CHECK` 无效 | 重试一次 → 仍失败则用**内置最小 WM 模式**（仅 map/raise/close，无装饰无合成）；同时发通知 | "桌面效果已简化，部分功能不可用" |
| **D2** | `ming-wm` 运行中崩溃 | `ming-session` 监督循环发现进程消失 | 立即 `ming-wm --replace`（保留 X 连接）；连续 3 次崩溃 → 进 D1 | 无（窗口不闪）；3 次后提示 |
| **D3** | `ming-shell` 起不来 | `Shell1.Ready` 5s 超时 | 重试一次 → 仍失败则**无 dock/顶栏**运行；快捷键 Win 键仍能打开启动器吗？——**不能**，改为在桌面右上角常驻一个"应用"按钮 | "桌面组件未启动，可点右上角按钮打开应用" |
| **D4** | `ming-shell` 运行中崩溃 | 监督循环 | 立即重启（≤ 1s）；dock/顶栏 300ms 内恢复；strut 重新写 | 短暂闪一下（可接受） |
| **D5** | `ming-settings` 崩溃 | `Settings1` 名字消失 | 重启；期间 `Set` 调用返回 `Unavailable`；各组件**继续用内存中的最后已知值**（不重置为默认） | 设置页显示"暂时无法保存" |
| **D6** | `ming-store` 崩溃 | 名字消失 | 重启；安装中的事务标记为 `failed`（可重试），清理临时文件 | 应用库显示"操作中断，请重试" |
| **D7** | `ming-updated` 崩溃 | 名字消失 / socket 不可连 | 重启；`Update1.State()` 从 `state.json` 恢复；`staging` 中的更新标记 `failed`（需重下） | 更新页显示"更新服务未响应" |
| **D8** | 通知守护崩溃 | 名字丢失 | 由 SHELL 自身实现 → 等同于 D4 | 短暂丢失通知 |
| **D9** | 网络不可用 | `Check()` 返回 `no-network` | 全部本地功能正常；`Store1.Search` 只用本地索引 | 中性提示，不是错误 |
| **D10** | 磁盘满 | 写盘失败 | `Settings1.Set` 返回 `Failed`；`Store1.Install` 拒绝；`Update1.Start` 拒绝 | "存储空间不足" + 清理入口 |
| **D11** | 配置文件损坏 | 解析失败 | 备份为 `.corrupt.<ts>`，用默认值启动，**一次**通知 | "部分设置已重置" |
| **D12** | greeter 崩溃 | greetd 监督 | greetd 自动重启 greeter；连续失败 → 退回文本 greeter（`agreety`） | 文本登录界面（可用但简陋） |
| **D13** | 锁屏起不来 | `Lock()` 200ms 无首帧 | 回退 `loginctl lock-session`；再失败 → 显示不可关闭的遮罩提示 | "锁屏组件异常，请手动关闭屏幕" |
| **D14** | OOBE 崩溃 | 监督循环 | 重启 OOBE；连续 3 次失败 → 标记 `oobe.completed=true` 并跳过（**不**把用户卡在引导里） | 直接进桌面 |

### 4.2 降级原则（硬规则）

1. **桌面永远可用**：任何单个组件崩溃都不得导致"黑屏/无 dock/无法启动应用"。降级路径必须被测试（`tests/test_de_degrade.py`）。
2. **不重置用户数据**：组件崩溃后重启，必须复用内存/磁盘中的最后已知状态，绝不静默重置为默认值。
3. **降级必须可见**：任何降级都要有一次性的用户可见提示（通知或顶栏图标），不允许静默降级。
4. **降级必须可恢复**：`Session1.RestartComponent()` 必须能从任何降级状态恢复回正常；`ming-session` 每 60s 尝试一次自动恢复。
5. **不连锁**：`ming-wm` 崩溃不得触发 `ming-shell` 重启（SHELL 只需重新读 EWMH 属性）；`ming-settings` 崩溃不得触发任何其他组件重启。

---

## 5. 关键数据流（三条主链路）

### 5.1 打开一个应用（从点击到窗口出现）

```
用户点 dock 项
  → ming-shell 读 .desktop → 构造 argv → 启动进程（不经过任何 D-Bus）
  → 应用连 X server → 创建窗口 → MapRequest
  → ming-wm: 读 WM_CLASS/_NET_WM_WINDOW_TYPE/WM_NORMAL_HINTS/_NET_WM_PID
            → 写 _NET_FRAME_EXTENTS → Reparent → MapWindow
            → 追加 _NET_CLIENT_LIST / _NET_CLIENT_LIST_STACKING
            → 写 _NET_ACTIVE_WINDOW + FOCUSED（按 focus_new_windows 策略）
  → ming-shell: 监听 root 属性变化 → dock 出现新项（读 _NET_WM_ICON 或 .desktop Icon）
```

**关键**：这条链路上**没有 D-Bus 业务调用**。启动应用是 SHELL 的本地动作，窗口管理是 WM 的本地动作，
SHELL 通过 X11 属性感知新窗口。这是有意设计——把最频繁的路径做短，2 GB 机器上少一次总线往返。

### 5.2 打开启动器（Win 键）

```
用户按 Win
  → ming-wm 的 grab 表命中 → 调 Shell1.ToggleLauncher()（异步，不等待返回）
  → ming-shell: 建/显示遮罩窗口（_NET_WM_WINDOW_TYPE 无特殊类型，override_redirect）
               → 抓键盘（XGrabKeyboard，失败则依赖 WM 转发）
               → 发 LauncherVisibleChanged(true)
  → 用户输入 → 本地搜索（应用索引在内存，启动时建好）
  → 回车 → 启动应用（同 5.1）→ 隐藏启动器（在应用 map 之后）
```

**关键**：启动器**不**改变 `_NET_ACTIVE_WINDOW`（见 EWMH 2.4）；它靠自己的 grab 拿键盘。

### 5.3 OTA 更新（从检查到重启）

```
设置页"检查更新" → Update1.Check()（立即返回）
  → ming-updated: checking → 拉签名清单 → 校验 Minisign → available
  → 发 StateChanged("available","")
  → 用户点"下载" → Update1.Start()（立即返回）
  → downloading → verifying（流式 SHA256）→ staging（写非活动槽）→ ready
  → 每阶段发 Progress(pct, phase, detail)
  → 用户点"重启" → Session1.Reboot()（带 token）
  → ming-updated: 写 GRUB 一次性条目 → rebooting → 重启
  → 启动后 ming-updated 比对 boot_id → post-boot-check
      成功 → done（通知"更新完成"）
      失败 → 自动回滚 → rolled_back（通知"已恢复到之前版本"）
```

**关键**：`Update1` 的所有方法**立即返回**；状态推进完全靠信号。UI 不得轮询 `State()`（只在收到 `StateChanged` 后补全一次）。

---

## 6. 总线与套接字清单

| 通道 | 地址/名字 | 权限 | 用途 |
|---|---|---|---|
| session bus | `DBUS_SESSION_BUS_ADDRESS` | 会话内 | 全部 `os.ming.*`（除 Update 的实际执行）、通知、ScreenSaver |
| system bus | `/run/dbus/system_bus_socket` | polkit | `org.freedesktop.login1`（只读 + 受限动作） |
| update socket | `/run/ming/update.sock` | `0660 root:ming-update` | `Update1` 代理到 `ming-updated`（system） |
| peer 白名单 | `/run/user/<uid>/ming/allowed-peers` | `0600` | 会话内调用方校验 |
| 授权 token | `/run/user/<uid>/ming/tokens/<uuid>` | `0600`，60s 过期 | 危险操作的确认凭证 |
| X server | `:0`（`DISPLAY`） | X auth | 窗口管理、合成、外壳绘制 |
| 会话日志 | `~/.local/state/ming/session.log` | `0600` | 诊断（不记录内容，只记录事件与错误） |

---

## 7. 命名与端口约定

| 类别 | 约定 | 示例 |
|---|---|---|
| D-Bus 总线名 | `os.ming.<Area>`（首字母大写） | `os.ming.Shell` |
| D-Bus 接口 | `os.ming.<Area><Version>` | `os.ming.Shell1` |
| 对象路径 | `/os/ming/<Area>` | `/os/ming/Shell` |
| 错误名 | `os.ming.Error.<Name>` | `os.ming.Error.Busy` |
| 设置键 | `<section>.<key>` | `dock.hide_mode` |
| 应用 id | `os.ming.app.<name>` 或 Flatpak id | `os.ming.app.files` |
| 组件名（`RestartComponent`） | 小写单词 | `shell`、`wm`、`settings`、`store`、`updated` |
| 令牌 | `--ming-<category>-<name>` | `--ming-color-accent` |
| X11 属性 | 严格按 EWMH/ICCCM 拼写，**不改名** | `_NET_WM_STATE_FULLSCREEN` |

---

## 8. 五个"一眼看懂"的判断

1. **改窗口行为 → 改 `ming-wm`；改外观 → 改 `ming-shell` + 令牌。** 两者不交叉。
2. **root 上的 `_NET_*` 只有 `ming-wm` 能写。** 任何人想改工作区/激活窗口/显示桌面，都调 WM。
3. **配置只有 `ming-settings` 能写。** 其他人只读（bootstrap 读一次）。
4. **关机/重启/注销/挂起只有 `ming-session` 能执行。** 并且必须带 token（除锁屏与挂起）。
5. **所有长操作立即返回 + 信号报进度。** 没有"调用后阻塞等待 30 秒"的接口。

---

**冻结声明**：本文件为冻结契约的索引层。组件边界、启动顺序、降级矩阵的变更属于架构变更，
必须走提案并经 PM + 全体 owner 签署。实现方不得为了局部方便而绕过上表的依赖方向。
