# Ming Desktop 1.0 — 配置与状态 Schema

> **状态：冻结契约 v1.0（frozen contract）**
> 本文件定义 Ming Desktop 1.0 的全部持久化格式：用户设置、外壳布局、键位、会话恢复，以及设计令牌与关怀模式倍率。
> 任何字段增删、类型变更、默认值变更**必须走提案**并经 PM + 实现 owner 签署。
> 客户端与实现方不得依赖本文件未列出的字段；未知字段必须被**保留**（不删除、不改写），以便降级兼容。

- 相关文件：`ming-desktop-ewmh-matrix.md`、`ming-desktop-dbus-api.md`、`ming-desktop-ipc-summary.md`
- 读取方：`ming-settings`（唯一写入者）、`ming-shell`、`ming-wm`、`ming-store`、OOBE、所有自研应用
- 格式：UTF-8 JSON，**不含注释**，2 空格缩进，键名 `snake_case`，尾随换行

---

## 0. 通用约定

### 0.1 文件位置与权限

| 路径 | 内容 | 模式 | 写入者 |
|---|---|---|---|
| `~/.config/ming/settings.json` | 用户设置（本文件第 1 章） | `0600` | `ming-settings` 独占 |
| `~/.config/ming/shell.json` | 外壳布局（第 2 章） | `0600` | `ming-shell` 独占（经 `Settings1` 代理） |
| `~/.config/ming/keybindings.json` | 键位（第 3 章） | `0600` | `ming-settings` |
| `~/.local/state/ming/session.json` | 会话恢复（第 4 章） | `0600` | `ming-session` |
| `~/.local/state/ming/notifications.jsonl` | 通知历史（追加） | `0600` | `ming-shell` |
| `~/.local/state/ming/session.log` | 会话日志（追加） | `0600` | 各组件 |
| `~/.cache/ming/` | 图标缓存、缩略图 | `0700` | 各组件 |

- 目录 `~/.config/ming/`、`~/.local/state/ming/` 由 `ming-session` 在启动时创建（`0700`）。
- 所有写入必须**原子**：同目录临时文件 → `fsync` → `rename` → `fsync` 目录。禁止就地截断重写。
- 所有文件必须支持**向前兼容**：读到未知键保留；读到未知枚举值 → 回退默认值并记 warning，**不**崩溃。
- 所有文件必须支持**向后兼容**：缺字段 → 用默认值补齐，并在下次写入时补全。

### 0.2 迁移

- `settings.json` 顶层 `schema_version`（整数，当前 `1`）。
- 启动时若 `schema_version < 1` 或缺失 → 执行迁移（备份为 `settings.json.v<old>.bak`）→ 写回新版本。
- 迁移必须**幂等**：重复执行结果相同。
- 迁移失败 → 使用默认值启动，把损坏文件重命名为 `settings.json.corrupt.<timestamp>`，并通过通知告知用户"部分设置已重置"（一次，不重复）。

### 0.3 写入路径的唯一性

- 任何组件**不得**直接写这些文件。唯一入口是 `os.ming.Settings1.Set()`（见 D-Bus 文档 3.3）。
- 例外：`ming-session` 写 `session.json`（它自己的状态）；`ming-shell` 写 `notifications.jsonl`。
- `ming-wm` 与 `ming-shell` 在**启动时**直接读 `settings.json` 一次（bootstrap），此后只走接口。
  这样即使 `ming-settings` 崩溃，桌面仍能按最后一次已知设置启动。

### 0.4 类型标记

本文件类型列使用 D-Bus 风格标记，与 `Settings1` 的 `v` 内层类型一一对应：

| 标记 | JSON 类型 | 说明 |
|---|---|---|
| `b` | boolean | |
| `u` | number（整数） | 无符号，0 起 |
| `i` | number（整数） | 有符号 |
| `d` | number（浮点） | |
| `s` | string | UTF-8 |
| `as` | array of string | |
| `a(ss)` | array of [string, string] | 二元组 |
| `a(u)` | array of number | |

---

## 1. `~/.config/ming/settings.json`

### 1.1 顶层结构

```json
{
  "schema_version": 1,
  "appearance": { "...": "..." },
  "desktop": { "...": "..." },
  "dock": { "...": "..." },
  "workspaces": { "...": "..." },
  "input": { "...": "..." },
  "notifications": { "...": "..." },
  "sound": { "...": "..." },
  "power": { "...": "..." },
  "session": { "...": "..." },
  "care": { "...": "..." },
  "privacy": { "...": "..." },
  "update": { "...": "..." },
  "store": { "...": "..." },
  "oobe": { "...": "..." }
}
```

- 设置键的完整名 = `<section>.<key>`（两层，小写 + 下划线）。
- `Settings1.List()` 返回的正是这些完整名。

### 1.2 `appearance`（外观）— 设置页「外观」

| 键 | 类型 | 默认值 | 范围/枚举 | 说明 | 生效方式 |
|---|---|---|---|---|---|
| `appearance.theme` | `s` | `"auto"` | `light` \| `dark` \| `auto` | 明暗主题；`auto` 跟随 `18:00–06:00` 或环境光（无传感器时按时间） | 重载 GTK CSS |
| `appearance.accent` | `s` | `"teal"` | `teal` \| `blue` \| `green` \| `purple` \| `orange` \| `red` \| `custom` | 强调色 | 重载 CSS 变量 |
| `appearance.accent_custom` | `s` | `""` | `^#[0-9a-f]{6}$` 或空 | 自定义强调色（仅当 `accent=custom`） | 重载 CSS |
| `appearance.wallpaper` | `s` | `"default"` | `default` \| 绝对路径 | 壁纸 | 合成器重绘 |
| `appearance.wallpaper_fit` | `s` | `"cover"` | `cover` \| `contain` \| `stretch` \| `center` \| `tile` | 适配方式 | 合成器重绘 |
| `appearance.font_family` | `s` | `"Noto Sans CJK SC"` | 已安装字体名 | 界面字体 | 重载 CSS |
| `appearance.font_size` | `u` | `14` | `10`–`24` | 正文字号（px，未乘关怀倍率） | 重载 CSS |
| `appearance.monospace_family` | `s` | `"Noto Sans Mono CJK SC"` | 已安装字体名 | 等宽字体（终端） | 应用启动时 |
| `appearance.titlebar_height` | `u` | `32` | `24`–`56` | SSD 标题栏高度（px） | WM 重算 frame extents |
| `appearance.corner_radius` | `u` | `10` | `0`–`24` | 窗口圆角（px）；0 = 直角 | 重载 CSS + 合成器 |
| `appearance.transparency` | `b` | `true` | | 允许 dock/弹层半透明 | 重载 CSS |
| `appearance.blur` | `b` | `false` | | 背景模糊（**默认关闭**：软件渲染下代价过高） | 合成器 |
| `appearance.shadows` | `b` | `true` | | 窗口阴影 | 合成器 |
| `appearance.animations` | `b` | `true` | | 界面动画总开关 | 重载 CSS |
| `appearance.lightweight` | `b` | `false` | | 桌面轻量模式，保留原动效及关怀偏好，与铭卫的应用内开关独立 | Shell 热切换为图标和标题，暂停窗口缩略图与 GTK 动效。ming-launch 下次启动应用时使用静态反馈，沿用环境变量优先级 |
| `appearance.cursor_theme` | `s` | `"Ming-Mint"` | 已安装光标主题 | 光标主题 | 全局 |
| `appearance.cursor_size` | `u` | `24` | `16`–`64` | 光标大小（px） | 全局 |
| `appearance.icon_theme` | `s` | `"Ming-Mint"` | 已安装图标主题 | 图标主题 | 重载 |
| `appearance.preset` | `s` | `"ming-mint"` | `ming-mint` \| `ming-mint-dark` \| `high-contrast` \| `custom` | 视觉预设；设置它时**原子地**改上面一组键 | 批量 |

- `appearance.preset` 是唯一允许"一键改多键"的机制。实现：`Set("appearance.preset", "high-contrast")` 内部展开为
  一组 `Set` 调用（同一次写盘），并发一个 `Changed` 信号流。若任一子键被单独修改，`preset` 自动变为 `custom`。
- `appearance.blur` 默认 `false`：在 2 GB / 软件渲染机器上，模糊会让拖动窗口从 60 fps 掉到 15 fps。
  设置页必须在开关旁给出这句解释（小白能理解的成本说明）。

### 1.3 `desktop`（桌面行为）— 设置页「桌面」

| 键 | 类型 | 默认值 | 范围/枚举 | 说明 |
|---|---|---|---|---|
| `desktop.show_icons` | `b` | `false` | | 桌面图标（开启后创建 `_NET_WM_WINDOW_TYPE_DESKTOP` 窗口） |
| `desktop.icon_size` | `u` | `48` | `32`–`96` | 桌面图标尺寸（px） |
| `desktop.icon_sort` | `s` | `"name"` | `name` \| `type` \| `modified` \| `manual` | 图标排序 |
| `desktop.window_focus` | `s` | `"click"` | `click` \| `follows` | 焦点模式（click = 点击聚焦；follows = 悬停聚焦） |
| `desktop.focus_new_windows` | `s` | `"smart"` | `always` \| `smart` \| `never` | 新窗口是否抢焦点。`smart` = 应用主动请求且非后台启动时才给 |
| `desktop.raise_on_focus` | `b` | `true` | | 聚焦时自动抬升 |
| `desktop.raise_delay` | `u` | `0` | `0`–`2000` | 悬停聚焦到抬升的延迟（ms） |
| `desktop.snap_windows` | `b` | `true` | | 拖到屏幕边缘时半屏吸附 |
| `desktop.snap_threshold` | `u` | `16` | `0`–`64` | 吸附触发距离（px）；0 = 关闭吸附 |
| `desktop.tile_on_drag` | `b` | `false` | | 拖到顶部时显示平铺选择器（v1 默认关，减少误触） |
| `desktop.double_click_titlebar` | `s` | `"maximize"` | `maximize` \| `shade` \| `minimize` \| `none` | 双击标题栏行为 |
| `desktop.middle_click_titlebar` | `s` | `"lower"` | `lower` \| `close` \| `none` | 中键点击标题栏行为 |
| `desktop.scroll_titlebar` | `s` | `"shade"` | `shade` \| `workspace` \| `none` | 标题栏滚轮行为 |
| `desktop.window_buttons` | `as` | `["minimize","maximize","close"]` | 子集 | 标题栏按钮顺序（左→右） |
| `desktop.button_position` | `s` | `"right"` | `left` \| `right` | 按钮位置 |

- `desktop.focus_new_windows = "smart"` 的实现：新窗口 map 时，若其 `_NET_WM_USER_TIME` 为 0 或早于当前焦点时间 → 不抢焦点，
  改置 `DEMANDS_ATTENTION`（见 EWMH 2.4 / 3.12）。这是小白最常抱怨的"打字打一半被弹窗打断"的解药。
- `desktop.window_buttons` 至少必须包含 `close`；非法值（缺 close）→ 拒绝并返回 `InvalidArgument`。

### 1.4 `dock`（Dock 栏）— 设置页「Dock」

| 键 | 类型 | 默认值 | 范围/枚举 | 说明 |
|---|---|---|---|---|
| `dock.visible` | `b` | `true` | | 用户期望可见性（与全屏抑制无关） |
| `dock.position` | `s` | `"bottom"` | `bottom` \| `left` \| `right` | 停靠边（不支持 top，避免与顶栏冲突） |
| `dock.icon_size` | `u` | `48` | `32`–`96` | 图标尺寸（px，未乘关怀倍率） |
| `dock.hide_mode` | `s` | `"intellihide"` | `never` \| `intellihide` \| `autohide` | 隐藏策略：`never` 常显；`intellihide` 有窗口遮挡时隐藏；`autohide` 指针离开即隐藏 |
| `dock.hide_delay` | `u` | `300` | `0`–`2000` | 隐藏前延迟（ms） |
| `dock.show_delay` | `u` | `120` | `0`–`1000` | 指针触边到显示的延迟（ms） |
| `dock.autohide_zone` | `u` | `4` | `1`–`16` | 触发显示的热区宽度（px） |
| `dock.zoom` | `b` | `true` | | 悬停放大 |
| `dock.zoom_max` | `u` | `140` | `110`–`180` | 最大放大百分比 |
| `dock.magnification` | `u` | `0` | `0`–`200` | 相邻图标放大衰减范围（px）；0 = 只放大当前 |
| `dock.indicator_style` | `s` | `"dot"` | `dot` \| `bar` \| `underline` \| `none` | 运行指示器样式 |
| `dock.show_running` | `b` | `true` | | 显示已运行但未固定的应用 |
| `dock.show_workspaces` | `b` | `false` | | 显示工作区切换器（v1 默认关：小白更习惯 Win+数字） |
| `dock.show_trash` | `b` | `true` | | 显示回收站 |
| `dock.show_separator` | `b` | `true` | | 固定区与运行区之间显示分隔 |
| `dock.pinned` | `as` | 见 2.2 | 应用 id 列表 | 固定项（顺序即显示顺序） |
| `dock.max_items` | `u` | `12` | `4`–`24` | 最多显示项数（含固定项），超出折叠进"更多" |

- `dock.hide_mode` 与 EWMH 的关系（**硬约束**）：
  - `never` → 始终写 `_NET_WM_STRUT_PARTIAL`，workarea 永久扣除。
  - `intellihide` / `autohide` → 隐藏时 strut **必须清零**；显示时写入。
  - 全屏期间无论何种模式都隐藏且 strut 清零（见 EWMH 8.3）。
- `dock.icon_size` 的实际渲染尺寸 = `round(dock.icon_size × care.icon_scale)`（见第 5 章）。

### 1.5 `workspaces`（工作区）— 设置页「工作区」

| 键 | 类型 | 默认值 | 范围/枚举 | 说明 |
|---|---|---|---|---|
| `workspaces.count` | `u` | `4` | `1`–`9` | 工作区数量（对应 `_NET_NUMBER_OF_DESKTOPS`） |
| `workspaces.names` | `as` | `["主","工作","娱乐","其他"]` | 长度 = count；每项 ≤ 64 字节 UTF-8 | 名称（对应 `_NET_DESKTOP_NAMES`） |
| `workspaces.wrap` | `b` | `true` | | 首尾循环切换 |
| `workspaces.switch_animation` | `s` | `"slide"` | `slide` \| `fade` \| `none` | 切换动画 |
| `workspaces.default_for_new_window` | `s` | `"current"` | `current` \| `primary` | 新窗口归属 |

- `names` 长度与 `count` 不一致时：多则截断、少则补空字符串（由 `ming-settings` 在写入时归一化，**不**报错）。
- 名称去重：允许重名，但 UI 提示"两个工作区同名，可能不好区分"（非阻塞提示）。

### 1.6 `input`（输入与键位）— 设置页「键盘与鼠标」

| 键 | 类型 | 默认值 | 范围/枚举 | 说明 |
|---|---|---|---|---|
| `input.keymap` | `s` | `"us"` | XKB 布局名 | 主键盘布局 |
| `input.keymap_variants` | `as` | `[]` | XKB variant 列表 | 布局变体（如 `intl`） |
| `input.keymap_toggle` | `s` | `"grp:alt_shift_toggle"` | XKB option | 布局切换键 |
| `input.repeat_delay` | `u` | `500` | `100`–`2000` | 按键重复延迟（ms） |
| `input.repeat_rate` | `u` | `25` | `5`–`100` | 重复速率（次/秒） |
| `input.tap_to_click` | `b` | `true` | | 触摸板轻触点击 |
| `input.natural_scroll` | `b` | `false` | | 自然滚动 |
| `input.scroll_speed` | `d` | `1.0` | `0.2`–`3.0` | 滚轮速度倍率 |
| `input.pointer_speed` | `d` | `1.0` | `0.2`–`3.0` | 指针速度倍率 |
| `input.accel_profile` | `s` | `"adaptive"` | `adaptive` \| `flat` | 指针加速曲线 |
| `input.left_handed` | `b` | `false` | | 左手鼠标 |
| `input.im_module` | `s` | `"fcitx5"` | `fcitx5` \| `ibus` \| `none` | 输入法框架 |

- 键位本身在 `keybindings.json`（第 3 章），**不**放在 `settings.json`，避免"改一个快捷键要重写整个设置文件"。

### 1.7 `notifications`（通知）— 设置页「通知」

| 键 | 类型 | 默认值 | 范围/枚举 | 说明 |
|---|---|---|---|---|
| `notifications.dnd` | `b` | `false` | | 免打扰（`critical` 仍显示） |
| `notifications.dnd_schedule` | `as` | `[]` | `["22:00-07:00"]` 形式 | 定时免打扰 |
| `notifications.position` | `s` | `"top-right"` | `top-right` \| `top-center` \| `bottom-right` | 弹出位置 |
| `notifications.timeout` | `u` | `5000` | `2000`–`30000` | 默认停留时间（ms） |
| `notifications.history_size` | `u` | `200` | `10`–`200` | 历史保留条数 |
| `notifications.show_on_lock` | `b` | `false` | | 锁屏时显示通知（**默认关**：隐私） |
| `notifications.show_on_fullscreen` | `b` | `false` | | 全屏时显示（**默认关**：不打扰） |
| `notifications.badge_on_dock` | `b` | `true` | | dock 图标显示未读角标 |
| `notifications.blocked_apps` | `as` | `[]` | 应用 id 列表 | 完全屏蔽的应用 |

### 1.8 `sound`（声音）— 设置页「声音」

| 键 | 类型 | 默认值 | 范围/枚举 | 说明 |
|---|---|---|---|---|
| `sound.output_volume` | `u` | `60` | `0`–`100` | 输出音量 |
| `sound.input_volume` | `u` | `60` | `0`–`100` | 输入音量 |
| `sound.muted` | `b` | `false` | | 静音 |
| `sound.effects_enabled` | `b` | `true` | | 系统音效（通知/错误） |
| `sound.effects_volume` | `u` | `40` | `0`–`100` | 音效音量（与输出音量独立） |
| `sound.default_output` | `s` | `""` | PulseAudio sink 名 | 默认输出设备（空 = 自动） |
| `sound.default_input` | `s` | `""` | PulseAudio source 名 | 默认输入设备 |

#### 1.8.1 27.0.2 原生事件音效的实际契约

现役 27.0.1 已使用同一用户文件中的 `audio.system_sounds`；为保全升级偏好，27.0.2 沿用此键和现有输出路由/系统实际音量、静音、勿扰，不引入并行开关或额外独立增益。下列四项都是明确的可选声音，新旧账户缺失时为 `false`。声音只反馈已确认结果，不替代视觉/读屏提示。

| 键 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `audio.system_sounds` | `b` | `true` | 已有全局音效开关 |
| `audio.sound_screenshot` | `b` | `false` | 用户实际截图新文件保存成功 |
| `audio.sound_storage_ready` | `b` | `false` | 外置物理存储的可访问挂载已获 GIO 与内核双确认；仅启用时创建监听 |
| `audio.sound_storage_ejected` | `b` | `false` | 用户明确弹出请求成功、相关全盘挂载消失且无已知依赖设备 |
| `audio.sound_task_complete` | `b` | `false` | 用户显式安装/更新且已核验成功，长于三秒 |

### 1.9 `power`（电源）— 设置页「电源」

| 键 | 类型 | 默认值 | 范围/枚举 | 说明 |
|---|---|---|---|---|
| `power.lid_action` | `s` | `"suspend"` | `nothing` \| `suspend` \| `hibernate` \| `shutdown` | 合盖行为（写 logind.conf.d，需 polkit） |
| `power.lid_action_docked` | `s` | `"nothing"` | 同上 | 外接显示器时合盖行为 |
| `power.power_key` | `s` | `"ask"` | `ask` \| `suspend` \| `shutdown` \| `nothing` | 电源键（`ask` = 弹确认框） |
| `power.idle_dim` | `u` | `300` | `0`–`3600`（0=关） | 空闲变暗（秒） |
| `power.idle_sleep_display` | `u` | `600` | `0`–`7200` | 空闲关闭显示器（秒） |
| `power.idle_suspend` | `u` | `1800` | `0`–`14400` | 空闲挂起（秒，0=从不） |
| `power.battery_low_pct` | `u` | `15` | `5`–`50` | 低电量警告阈值（%） |
| `power.battery_critical_pct` | `u` | `5` | `1`–`20` | 极低电量强制挂起阈值（%） |

- `power.idle_suspend` 必须 > `power.idle_sleep_display`（否则归一化为 `idle_sleep_display + 60`）。

### 1.10 `session`（会话）— 设置页「会话与启动」

| 键 | 类型 | 默认值 | 范围/枚举 | 说明 |
|---|---|---|---|---|
| `session.restore_apps` | `b` | `true` | | 登录时恢复上次的应用与窗口位置 |
| `session.lock_on_suspend` | `b` | `true` | | 挂起前自动锁屏（**危险键**，需 token） |
| `session.lock_on_screen_off` | `b` | `true` | | 关屏时锁屏 |
| `session.lock_timeout` | `u` | `300` | `0`–`3600`（0=立即） | 空闲多久自动锁屏（秒） |
| `session.lock_on_resume` | `b` | `true` | | 唤醒后要求重新验证 |
| `session.auto_login` | `b` | `false` | | 自动登录（需 root；OOBE 时可选） |
| `session.startup_apps` | `as` | `[]` | `.desktop` 文件名列表 | 登录时启动的应用 |
| `session.confirm_logout` | `b` | `true` | | 注销前确认 |
| `session.confirm_shutdown` | `b` | `true` | | 关机前确认（**默认必须为 true**，不可通过 UI 关闭到 false 而不经二次确认） |

### 1.11 `care`（关怀模式）— 设置页「无障碍」

| 键 | 类型 | 默认值 | 范围/枚举 | 说明 |
|---|---|---|---|---|
| `care.enabled` | `b` | `false` | | 关怀模式总开关（影响令牌，见第 5 章） |
| `care.icon_scale` | `d` | `1.25` | `1.0`–`1.6` | 图标基准尺寸倍率 |
| `care.text_scale` | `d` | `1.25` | `1.0`–`2.0` | 字号倍率 |
| `care.contrast` | `s` | `"high"` | `normal` \| `high` \| `maximum` | 对比度档位 |
| `care.motion` | `s` | `"reduced"` | `normal` \| `reduced` \| `none` | 动效档位 |
| `care.cursor_scale` | `d` | `1.5` | `1.0`–`2.0` | 光标倍率 |
| `care.focus_ring` | `b` | `true` | | 显示粗焦点框（键盘导航可见） |
| `care.click_delay` | `u` | `0` | `0`–`1000` | 点击防误触延迟（ms） |
| `care.larger_hit_targets` | `b` | `true` | | 扩大可点击区域到 ≥44×44 px |
| `care.read_aloud` | `b` | `false` | | 读屏（依赖 `orca`，未安装时 `NotSupported`） |
| `care.sticky_keys` | `b` | `false` | | 粘滞键 |
| `care.slow_keys` | `b` | `false` | | 慢速键（需按住 500 ms） |
| `care.double_click_speed` | `u` | `400` | `200`–`1200` | 双击判定间隔（ms） |
| `care.show_labels` | `b` | `true` | | dock/工具栏图标下显示文字标签 |

- 关怀模式的具体倍率与令牌覆盖见**第 5 章**（冻结值）。
- `care.read_aloud = true` 但 `orca` 未安装 → `Set` 返回 `NotSupported`，UI 显示"未安装读屏组件"。

### 1.12 `privacy`（隐私）— 设置页「隐私」

| 键 | 类型 | 默认值 | 范围/枚举 | 说明 |
|---|---|---|---|---|
| `privacy.telemetry` | `b` | `false` | | 诊断数据上传（**危险键**，需 token；**默认关**） |
| `privacy.telemetry_level` | `s` | `"basic"` | `basic` \| `full` | 上传级别 |
| `privacy.camera_indicator` | `b` | `true` | | 摄像头使用指示（不可关闭，仅展示状态；设为 false 返回 `NotAuthorized`） |
| `privacy.mic_indicator` | `b` | `true` | | 麦克风使用指示（同上） |
| `privacy.screen_lock_on_close` | `b` | `true` | | 合盖时锁屏 |
| `privacy.clear_history_on_logout` | `b` | `false` | | 注销时清除最近文件记录 |

### 1.13 `update`（更新）— 设置页「更新」

| 键 | 类型 | 默认值 | 范围/枚举 | 说明 |
|---|---|---|---|---|
| `update.auto_check` | `b` | `true` | | 自动检查更新 |
| `update.check_interval_hours` | `u` | `6` | `1`–`168` | 检查间隔（小时，±10% 抖动） |
| `update.channel` | `s` | `"stable"` | `stable` \| `beta` \| `lts` | 更新通道（**危险键**，需 token） |
| `update.auto_download` | `b` | `false` | | 自动下载（**默认关**：2 GB 机器上后台下载会明显拖慢） |
| `update.auto_reboot` | `b` | `false` | | 就绪后自动重启（**默认关**，且 UI 必须强提示） |
| `update.metered_ok` | `b` | `false` | | 允许在计费网络下载 |
| `update.mirror` | `s` | `""` | URL 或空 | 自定义镜像（空 = 自动选择 `ming.sca-hub.cn` → `ming.scallion.uno`） |

### 1.14 `store`（应用库）— 设置页「应用库」

| 键 | 类型 | 默认值 | 范围/枚举 | 说明 |
|---|---|---|---|---|
| `store.auto_update_apps` | `b` | `true` | | 自动更新已安装应用 |
| `store.auto_update_interval_hours` | `u` | `24` | `1`–`720` | 自动更新间隔 |
| `store.show_unverified` | `b` | `false` | | 显示未签名/第三方源的应用（默认关：小白安全） |
| `store.install_user_scope` | `b` | `true` | | 优先用户级安装（无需密码） |
| `store.sources` | `as` | `["ming","flathub"]` | 源名列表 | 启用的软件源 |

### 1.15 `oobe`（首次启动引导）

| 键 | 类型 | 默认值 | 范围/枚举 | 说明 |
|---|---|---|---|---|
| `oobe.completed` | `b` | `false` | | OOBE 是否完成 |
| `oobe.completed_version` | `s` | `""` | 版本号 | 完成时的系统版本（版本升级后可要求"新功能介绍"） |
| `oobe.language` | `s` | `""` | BCP-47 | 选择的语言（空 = 跟随安装器） |
| `oobe.timezone` | `s` | `""` | IANA 时区 | 时区 |
| `oobe.theme_choice` | `s` | `""` | `light` \| `dark` \| `auto` | 选择的主题 |
| `oobe.care_choice` | `b` | `false` | | 是否开启关怀模式 |
| `oobe.account_created` | `b` | `false` | | 是否已创建在线账户（可选步骤） |

- OOBE 必须可**中断并续做**：每一步完成即写回，中断后从下一步继续（小白可能中途关机）。
- 仅安装程序在创建账户之前确认资料区为空，并在新系统和共享资料区写入匹配的安装凭据后，拥有者才会在第一次登录时自动进入引导。升级、切槽、回滚、重新登录、其他本地账户和试用会话均不会因配置缺失而重新进入。
- `/home/.ming-first-run/answer` 的首字节记录待完成 P、已完成 D 或主动跳过 S。跳过与完成均同步保留旧版的 `oobe.completed=true`。损坏、缺失或身份不匹配时不自动重建。该记录只管理界面，不参与身份认证和授权。

### 1.16 设置页映射总表

| 设置页 | 包含的 section |
|---|---|
| 外观 | `appearance` |
| 桌面 | `desktop` |
| Dock | `dock` |
| 工作区 | `workspaces` |
| 键盘与鼠标 | `input`（+ 键位入口，跳 `keybindings.json`） |
| 通知 | `notifications` |
| 声音 | `sound` |
| 电源 | `power` |
| 会话与启动 | `session` |
| 无障碍（关怀模式） | `care` |
| 隐私 | `privacy` |
| 更新 | `update` |
| 应用库 | `store` |
| 关于 | （只读：版本、硬件、诊断） |

- **一个设置中心**：所有设置必须在这 14 个页面内可达；不得出现"必须去另一个应用改"的设置（终端的 `xfconf`/`gsettings` 一律不可作为唯一入口）。

---

## 2. `~/.config/ming/shell.json`

外壳布局状态。由 `ming-shell` 独占写入（经 `Settings1` 代理），因为它随用户拖拽/调整而变化，写频率高于 `settings.json`。

### 2.1 顶层结构

```json
{
  "schema_version": 1,
  "topbar": { },
  "dock": { },
  "workspaces": { },
  "components": { }
}
```

### 2.2 `topbar`（顶栏）

| 键 | 类型 | 默认值 | 范围 | 说明 |
|---|---|---|---|---|
| `topbar.enabled` | `b` | `true` | | 是否显示顶栏 |
| `topbar.position` | `s` | `"top"` | `top` \| `bottom` | 位置（`bottom` 时 dock 自动改为 `left`/`right`，需提示用户） |
| `topbar.height` | `u` | `32` | `24`–`56` | 高度（px，未乘关怀倍率） |
| `topbar.autohide` | `b` | `false` | | 自动隐藏 |
| `topbar.transparent` | `b` | `true` | | 半透明 |
| `topbar.show_clock` | `b` | `true` | | 显示时钟 |
| `topbar.clock_format` | `s` | `"24h"` | `12h` \| `24h` \| `custom` | 时间格式 |
| `topbar.clock_custom` | `s` | `""` | strftime 格式 | 自定义格式 |
| `topbar.show_date` | `b` | `true` | | 时钟旁显示日期 |
| `topbar.show_battery` | `b` | `true` | | 电池指示（无电池时自动隐藏） |
| `topbar.show_network` | `b` | `true` | | 网络指示 |
| `topbar.show_volume` | `b` | `true` | | 音量指示 |
| `topbar.show_status` | `b` | `true` | | 状态中心入口（通知数角标） |
| `topbar.left_items` | `as` | `["launcher","workspace-name"]` | 组件名列表 | 左侧组件顺序 |
| `topbar.right_items` | `as` | `["volume","network","battery","status","clock"]` | 组件名列表 | 右侧组件顺序 |
| `topbar.center_items` | `as` | `[]` | 组件名列表 | 居中组件（默认空） |

- 允许的组件名（冻结）：`launcher`、`workspace-name`、`clock`、`battery`、`network`、`volume`、`status`、`user`、
  `spacer`（弹性空白）、`separator`。
- 未知组件名 → 忽略该项并记 warning（不崩溃）。

### 2.3 `dock`

`shell.json` 的 dock 部分只存**布局状态**，用户偏好（尺寸/隐藏策略）在 `settings.json` 的 `dock.*`。

| 键 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `dock.pinned` | `a(ss)` | 见下 | `[app_id, desktop_file]` 列表，顺序即显示顺序 |
| `dock.pinned_version` | `u` | `1` | 结构版本（升级时迁移） |
| `dock.recent` | `as` | `[]` | 最近启动的 app_id（最多 8 个，供"最近使用"区） |
| `dock.hidden_overflow` | `as` | `[]` | 用户从"更多"里手动隐藏的项 |

**默认固定项（冻结，首次登录写入）**：

| 顺序 | app_id | desktop 文件 | 说明 |
|---|---|---|---|
| 1 | `os.ming.app.launcher` | `ming-launcher.desktop` | 应用启动器（始终第一项，不可移除） |
| 2 | `os.ming.app.files` | `ming-files.desktop` | 文件 |
| 3 | `os.ming.app.browser` | `ming-browser.desktop` | 浏览器 |
| 4 | `os.ming.app.terminal` | `ming-terminal.desktop` | 终端（**默认保留**：电源用户需要，但小白不必用） |
| 5 | `os.ming.app.store` | `ming-store.desktop` | 应用库 |
| 6 | `os.ming.app.settings` | `ming-settings.desktop` | 设置 |

- `os.ming.app.launcher` **不可**从 `pinned` 移除（`Set` 时拒绝并返回 `InvalidArgument`）。
- 固定项引用的 `.desktop` 不存在时：保留条目但在 UI 上显示为"已失效"（灰色 + 可移除），**不**自动删除
  （用户可能只是暂时卸载，重装后应恢复）。

### 2.4 `workspaces`（布局部分）

| 键 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `workspaces.last_active` | `u` | `0` | 上次注销时的工作区索引（仅用于恢复） |
| `workspaces.per_monitor` | `b` | `false` | 保留字段；v1 **必须**为 false（见 EWMH ADR-04） |

### 2.5 `components`（组件可见性）

| 键 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `components.launcher` | `b` | `true` | 启动器可用（关闭后 Win 键无响应；仅企业模式） |
| `components.osd` | `b` | `true` | OSD 提示 |
| `components.notifications` | `b` | `true` | 通知守护 |
| `components.topbar` | `b` | `true` | 顶栏（与 `topbar.enabled` 同步，后者为真相） |
| `components.dock` | `b` | `true` | dock（与 `dock.visible` 同步，后者为真相） |
| `components.desktop_icons` | `b` | `false` | 桌面图标层 |
| `components.screensaver_inhibit` | `b` | `true` | 允许应用抑制锁屏 |

- `components.*` 与 `settings.json` 的对应键重复时，以 `settings.json` 为准（`shell.json` 是缓存视图）。
  这必须在实现里明确，否则会出现"两个开关互相覆盖"的经典 bug。

---

## 3. `~/.config/ming/keybindings.json`

### 3.1 结构

```json
{
  "schema_version": 1,
  "bindings": {
    "<action_id>": ["<accelerator>", "..."]
  }
}
```

- `action_id` 是稳定标识（冻结，不得改名）；`accelerator` 使用 GTK 加速器语法（`<Super>space`、`<Primary><Alt>t`）。
- 一个 action 可绑多个加速器（数组）；空数组 = 未绑定（但 `critical` 类动作不允许为空，见 3.3）。
- 冲突检测：同一加速器绑到两个 action → 后写入的被拒绝（`InvalidArgument`，`data` 指出冲突的 action）。

### 3.2 默认键位表（冻结）

`Super` = Win 键。以下为出厂默认值。

#### 启动器与外壳

| action_id | 默认加速器 | 说明 | 可改 |
|---|---|---|---|
| `launcher.toggle` | `<Super>` | 打开/关闭应用启动器 | 是 |
| `launcher.search` | `<Super>space` | 打开启动器并聚焦搜索 | 是 |
| `shell.show_desktop` | `<Super>d` | 显示/隐藏桌面 | 是 |
| `shell.toggle_dock` | `<Super>h` | 显示/隐藏 dock | 是 |
| `shell.osd_volume_up` | `<XF86AudioRaiseVolume>` | 音量 +5 | 是 |
| `shell.osd_volume_down` | `<XF86AudioLowerVolume>` | 音量 −5 | 是 |
| `shell.osd_mute` | `<XF86AudioMute>` | 静音切换 | 是 |
| `shell.osd_brightness_up` | `<XF86MonBrightnessUp>` | 亮度 +10 | 是 |
| `shell.osd_brightness_down` | `<XF86MonBrightnessDown>` | 亮度 −10 | 是 |

#### 窗口

| action_id | 默认加速器 | 说明 | 可改 |
|---|---|---|---|
| `window.close` | `<Alt>F4` | 关闭当前窗口 | 是 |
| `window.minimize` | `<Super>comma` | 最小化 | 是 |
| `window.maximize` | `<Super>Up` | 最大化/还原 | 是 |
| `window.fullscreen` | `F11` | 全屏（转发给应用优先） | 是 |
| `window.toggle_above` | `<Super>a` | 置顶切换 | 是 |
| `window.move` | `<Alt>F7` | 键盘移动窗口 | 是 |
| `window.resize` | `<Alt>F8` | 键盘缩放窗口 | 是 |
| `window.snap_left` | `<Super>Left` | 吸附左半屏 | 是 |
| `window.snap_right` | `<Super>Right` | 吸附右半屏 | 是 |
| `window.cycle` | `<Alt>Tab` | 切换窗口 | 是 |
| `window.cycle_reverse` | `<Alt><Shift>Tab` | 反向切换 | 是 |
| `window.cycle_same_app` | `<Alt>grave` | 同应用窗口切换 | 是 |

#### 工作区

| action_id | 默认加速器 | 说明 | 可改 |
|---|---|---|---|
| `workspace.switch.1` … `.9` | `<Super>1` … `<Super>9` | 切到工作区 N | 是 |
| `workspace.move.1` … `.9` | `<Super><Shift>1` … `<Super><Shift>9` | 把窗口移到工作区 N | 是 |
| `workspace.next` | `<Super>Page_Down` | 下一个工作区 | 是 |
| `workspace.prev` | `<Super>Page_Up` | 上一个工作区 | 是 |
| `workspace.move_next` | `<Super><Shift>Page_Down` | 窗口移到下一工作区 | 是 |
| `workspace.move_prev` | `<Super><Shift>Page_Up` | 窗口移到上一工作区 | 是 |

#### 会话与安全

| action_id | 默认加速器 | 说明 | 可改 |
|---|---|---|---|
| `session.lock` | `<Super>l` | 锁屏 | **否**（安全动作，必须始终可用） |
| `session.lock_alt` | `<Primary><Alt>l` | 锁屏（兼容旧习惯） | 是 |
| `session.shutdown_dialog` | `<Super>Escape` | 打开电源菜单（关机/重启/注销/锁定） | **否** |
| `session.logout` | `<Super><Shift>q` | 注销（带确认） | 是 |
| `session.suspend` | `<Super><Shift>s` | 挂起 | 是 |

#### 截图与录屏

| action_id | 默认加速器 | 说明 | 可改 |
|---|---|---|---|
| `screenshot.region` | `<Super><Shift>4` | 区域截图 | 是 |
| `screenshot.window` | `<Super><Shift>3` | 窗口截图 | 是 |
| `screenshot.full` | `<Print>` | 全屏截图 | 是 |
| `screenshot.clipboard` | `<Primary><Print>` | 全屏截图到剪贴板 | 是 |
| `screenshot.record_toggle` | `<Super><Shift>r` | 开始/停止录屏 | 是 |

#### 应用与系统

| action_id | 默认加速器 | 说明 | 可改 |
|---|---|---|---|
| `app.terminal` | `<Primary><Alt>t` | 打开终端 | 是 |
| `app.files` | `<Super>e` | 打开文件管理器 | 是 |
| `app.settings` | `<Super>i` | 打开设置中心 | 是 |
| `app.store` | `<Super>s` | 打开应用库 | 是 |
| `app.notifications` | `<Super>n` | 打开通知中心 | 是 |
| `system.care_mode_toggle` | `<Super><Alt>c` | 切换关怀模式 | 是 |
| `system.screenshot_tool` | `<Super><Shift>s` | 打开截图工具（含延时/标注） | 是 |

- **`<Print>` 与 `<Super><Shift>3/4` 双绑**：老习惯与新习惯都要照顾；两者不冲突。
- `session.lock` 与 `session.shutdown_dialog` 标记为**不可改**（`Set` 返回 `NotAuthorized`）。
  理由：小白最容易把自己锁在"没有锁屏键"的状态里；这两个是安全底线。
- 所有 `<Super>数字` 键在工作区数 < 9 时，超出范围的绑定为 no-op（不报错，不弹 OSD）。

### 3.3 校验规则

| 规则 | 行为 |
|---|---|
| 加速器语法非法 | `Set` 返回 `InvalidArgument`，`data` 给出正确语法示例 |
| 冲突（同加速器两 action） | `InvalidArgument`，`data` 指出冲突方 |
| 绑定被系统占用（如 `<Super>l` 在 `critical` 列表） | `NotAuthorized` |
| 空数组（解绑） | 允许，但 `critical` 动作（`session.lock`、`session.shutdown_dialog`）拒绝 |
| 未知 `action_id` | `NotFound` |
| 保留前缀（`<Super><Ctrl><Alt>` 三修饰） | 允许，但记 warning（可能是用户误操作） |

### 3.4 与 WM 的衔接

- `ming-settings` 修改键位后，必须调用 `os.ming.Session1.RestartComponent("wm")`？——**不**。
  键位由 `ming-wm` 的 grab 表驱动，通过内部 D-Bus 方法 `_ReloadKeybindings()` 热重载（不重启 WM，避免打断用户）。
- 热重载必须原子：先构建新 grab 表，成功后再替换旧的；失败则保留旧表并返回 `Failed`（不得出现"全部快捷键失效"）。

---

## 4. `~/.local/state/ming/session.json`

会话恢复数据。由 `ming-session` 在注销/关机/挂起前写入，登录时读取。

### 4.1 最小字段集（冻结）

```json
{
  "schema_version": 1,
  "saved_at": 1767225600,
  "saved_reason": "logout",
  "session_id": "c1f0...",
  "workspaces": {
    "count": 4,
    "current": 1,
    "names": ["主", "工作", "娱乐", "其他"]
  },
  "displays": [
    { "name": "eDP-1", "x": 0, "y": 0, "width": 1920, "height": 1080, "primary": true }
  ],
  "windows": [
    {
      "app_id": "os.ming.app.files",
      "wm_class": ["ming-files", "MingFiles"],
      "title": "主目录",
      "workspace": 0,
      "x": 120, "y": 80, "width": 900, "height": 620,
      "maximized": false,
      "fullscreen": false,
      "display": "eDP-1",
      "stack_index": 3
    }
  ]
}
```

| 字段 | 类型 | 必需 | 说明 |
|---|---|---|---|
| `schema_version` | `u` | 是 | 当前 `1` |
| `saved_at` | `u` | 是 | Unix 时间戳（秒） |
| `saved_reason` | `s` | 是 | `logout` \| `shutdown` \| `reboot` \| `suspend` \| `crash` |
| `session_id` | `s` | 是 | 会话 UUID；与 `loginctl` 的会话 ID 不同（后者每次登录都变） |
| `workspaces.count` | `u` | 是 | 工作区数 |
| `workspaces.current` | `u` | 是 | 当前工作区（0 基） |
| `workspaces.names` | `as` | 是 | 工作区名（用于工作区数被外部改动后仍能恢复名字） |
| `displays[]` | `a(...)` | 是 | 保存时的显示器拓扑（用于判断"拓扑是否变化"） |
| `displays[].name` | `s` | 是 | RandR 输出名 |
| `displays[].x/y/width/height` | `u` | 是 | 几何 |
| `displays[].primary` | `b` | 是 | 是否主屏 |
| `windows[]` | `a(...)` | 是（可为空） | 窗口列表 |
| `windows[].app_id` | `s` | 是 | 应用 id（用于找 `.desktop` 重启应用） |
| `windows[].wm_class` | `as` | 是 | `[instance, class]`（`app_id` 找不到时的回退匹配） |
| `windows[].title` | `s` | 是 | 窗口标题（仅用于 UI 展示"将恢复：主目录"） |
| `windows[].workspace` | `u` | 是 | 所属工作区 |
| `windows[].x/y/width/height` | `i` | 是 | **客户端区域**几何（不含 frame extents）；`x/y` 可为负 |
| `windows[].maximized` | `b` | 是 | 是否最大化 |
| `windows[].fullscreen` | `b` | 是 | 是否全屏（恢复时**不**自动进入全屏，只记录） |
| `windows[].display` | `s` | 是 | 所在显示器名 |
| `windows[].stack_index` | `u` | 是 | 叠放序号（0 = 最底） |

- **不保存**：窗口内容、应用内部状态、未保存的文档、剪贴板、滚动位置。恢复的是"窗口框架"，不是"应用状态"。
  这条必须写进 UI 说明（"应用会重新打开，但未保存的内容无法恢复"），否则用户会误以为会话恢复等于应用状态恢复。

### 4.2 恢复规则

| 情况 | 行为 |
|---|---|
| 显示器拓扑与保存时**一致** | 按保存的几何恢复 |
| 显示器拓扑**变化**（数量/分辨率） | 按相对位置（百分比）映射到新拓扑；完全在屏外的窗口移入主屏并居中 |
| 应用已卸载（`app_id` 找不到） | 跳过该窗口，不报错 |
| 应用启动失败 | 跳过，记日志；超过 3 个失败 → 通知"部分应用未能恢复" |
| `saved_at` 超过 7 天 | 仍恢复（用户可能长期关机），但**不**恢复窗口位置（只恢复应用与工作区） |
| `saved_reason = crash` | 恢复，并在恢复后显示一次提示"上次会话异常结束" |
| `session.restore_apps = false` | 完全不读 `windows[]`，只恢复工作区数与当前工作区 |
| 恢复过程中用户操作了 | 立即中止恢复（不覆盖用户的当前操作） |

- 恢复必须是**渐进**的：每个窗口启动后立即按记录位置放置，不做"等全部启动完再排布"（后者会让用户干等）。
- 恢复时**不**抢焦点：焦点给第一个恢复的窗口，但不切工作区（保持用户当前所在工作区）。
- 单个窗口的恢复几何必须经过 `WM_NORMAL_HINTS` 约束（应用可能已改变最小尺寸）。

### 4.3 写入时机与原子性

- 写入时机：`Session1.Logout/Reboot/Shutdown` 的步骤 5、`PrepareForSleep(true)`、`ming-session` 收到 `SIGTERM`、
  每 5 分钟自动快照（仅在窗口集合变化时）。
- 写入必须原子且**快速**（≤ 50 ms）：会话终止路径上不能因为写 JSON 而卡住。
  实现：在内存中序列化 → 写临时文件 → rename；若超时则放弃本次写入（保留上一次的快照）。
- 文件大小上限 256 KB；超过时按 `stack_index` 从低到高丢弃窗口（保留最上层的）。
  2 GB 机器上不该有 500 个窗口，但必须防住。

---

## 5. 设计令牌 `ming-ui-tokens`

### 5.1 定位与消费方式

- 令牌是**唯一**的视觉常量来源。任何组件（SHELL、设置、文件、商店、通知、锁屏、greeter）**不得**硬编码颜色/间距/字号。
- 实现形态：`ming-ui-tokens` 是一个**生成器**（`ming-tokens-gen`，随 SHELL 启动或设置变化时运行），
  读取 `settings.json` + 关怀模式 → 输出一份 GTK4 CSS：

```
~/.cache/ming/tokens.css          ← 生成的 CSS（含 :root 变量）
~/.cache/ming/tokens.json         ← 同一份数据的机器可读形式（供非 GTK 组件、greeter、HTML 预览）
```

- 加载方式：`ming-shell` 与所有 GTK4 应用在启动时 `gtk_css_provider_load_from_path(~/.cache/ming/tokens.css)`，
  并**在文件变化时重载**（`GFileMonitor`）。设置改动 → 重新生成 → 所有应用在 ≤ 200 ms 内更新，**无需重启应用**。
- CSS 变量命名：`--ming-<category>-<name>`，全部挂在 `:root`（GTK4 支持 `:root` 选择器与 `var()`）。

### 5.2 颜色令牌（明暗两套，冻结）

**浅色（`theme=light`）**

| 令牌 | 值 | 用途 |
|---|---|---|
| `color-canvas` | `#F4F7F3` | 窗口/页面背景 |
| `color-surface` | `#FFFFFF` | 卡片/输入框/面板 |
| `color-surface-elevated` | `#FBFDFB` | 浮层、菜单、弹层 |
| `color-surface-subtle` | `#EEF5F1` | 次级区块、hover 底 |
| `color-surface-sunken` | `#E8EFEA` | 凹陷区（进度槽、分隔带） |
| `color-border` | `#D7E4DE` | 常规边框/分隔线 |
| `color-border-strong` | `#B9CDC4` | 强调边框（输入聚焦前） |
| `color-text` | `#1B2320` | 主文字 |
| `color-text-muted` | `#5B6B64` | 次要文字、说明 |
| `color-text-disabled` | `#9AA8A2` | 禁用文字 |
| `color-text-inverse` | `#FFFFFF` | 深底上的文字 |
| `color-accent` | `#2F8A7D` | 主强调色（Ming Mint 青绿） |
| `color-accent-strong` | `#1F7668` | 强调色 hover/pressed |
| `color-accent-soft` | `#DCEBE6` | 强调色浅底（选中行） |
| `color-accent-text` | `#FFFFFF` | 强调色上的文字 |
| `color-success` | `#2E8B68` | 成功 |
| `color-warning` | `#B7791F` | 警告 |
| `color-danger` | `#C24B4B` | 危险/删除 |
| `color-danger-strong` | `#A63B3B` | 危险 hover |
| `color-info` | `#2F7EA8` | 信息 |
| `color-focus` | `#3AAE99` | 焦点框 |
| `color-overlay-scrim` | `rgba(12, 20, 17, 0.42)` | 遮罩（启动器/对话框底） |
| `color-shadow` | `rgba(23, 72, 60, 0.18)` | 阴影基色 |
| `color-dock-bg` | `rgba(255, 255, 255, 0.82)` | dock 背景（半透明） |
| `color-topbar-bg` | `rgba(255, 255, 255, 0.88)` | 顶栏背景 |
| `color-notification-bg` | `#FFFFFF` | 通知背景（**不透明**：文字不得叠壁纸） |

**深色（`theme=dark`）**

| 令牌 | 值 |
|---|---|
| `color-canvas` | `#121917` |
| `color-surface` | `#1A2421` |
| `color-surface-elevated` | `#212D29` |
| `color-surface-subtle` | `#182320` |
| `color-surface-sunken` | `#0E1513` |
| `color-border` | `#2C3B36` |
| `color-border-strong` | `#3F534C` |
| `color-text` | `#E8F0EC` |
| `color-text-muted` | `#A3B5AE` |
| `color-text-disabled` | `#6B7C76` |
| `color-text-inverse` | `#101715` |
| `color-accent` | `#4FB3A2` |
| `color-accent-strong` | `#6AC9B8` |
| `color-accent-soft` | `#1E3A34` |
| `color-accent-text` | `#0B1412` |
| `color-success` | `#4FBF94` |
| `color-warning` | `#E0A64B` |
| `color-danger` | `#E07070` |
| `color-danger-strong` | `#F08A8A` |
| `color-info` | `#6AB4D8` |
| `color-focus` | `#6AC9B8` |
| `color-overlay-scrim` | `rgba(0, 0, 0, 0.58)` |
| `color-shadow` | `rgba(0, 0, 0, 0.45)` |
| `color-dock-bg` | `rgba(26, 36, 33, 0.84)` |
| `color-topbar-bg` | `rgba(26, 36, 33, 0.88)` |
| `color-notification-bg` | `#1E2A26` |

**强调色变体（`appearance.accent`，只替换 accent 三件套）**

| `accent` | `color-accent` | `color-accent-strong` | `color-accent-soft`（浅/深） |
|---|---|---|---|
| `teal`（默认） | `#2F8A7D` | `#1F7668` | `#DCEBE6` / `#1E3A34` |
| `blue` | `#2F6FA8` | `#245A8A` | `#DCE8F1` / `#1C3040` |
| `green` | `#3E8B4E` | `#2F703C` | `#DFEDE1` / `#1D3322` |
| `purple` | `#7A5AA8` | `#644A8C` | `#E7E1F1` / `#2C2340` |
| `orange` | `#B5762F` | `#96601F` | `#F3E6D6` / `#3A2A18` |
| `red` | `#B04A4A` | `#943B3B` | `#F1DCDC` / `#3A1E1E` |
| `custom` | 由 `appearance.accent_custom` 派生 | 亮度 ×0.85 | 亮度 ×0.92 + 去饱和 |

- 深色主题下的强调色必须比浅色主题**亮一档**（已在表中体现），否则在深底上对比度不足（WCAG AA 需 ≥ 4.5:1）。
- 生成器必须校验对比度：正文/背景 ≥ 4.5:1，大字/图标 ≥ 3:1；不满足时自动向安全方向微调并在 `tokens.json` 里记 `adjusted: true`。

### 5.3 间距阶梯（4 px 基准，冻结）

| 令牌 | 值 | 典型用途 |
|---|---|---|
| `space-0` | `0` | 清零 |
| `space-1` | `4px` | 图标与文字之间（紧凑） |
| `space-2` | `8px` | 控件内边距、列表项间距 |
| `space-3` | `12px` | 卡片内边距（小） |
| `space-4` | `16px` | 卡片内边距、区块间距 |
| `space-5` | `20px` | 页面左右边距（窄） |
| `space-6` | `24px` | 页面边距、区块大间距 |
| `space-8` | `32px` | 区块之间 |
| `space-10` | `40px` | 页面顶部留白 |
| `space-12` | `48px` | 大区块分隔 |
| `space-16` | `64px` | 空状态插图留白 |

- 关怀模式下 `space-1` … `space-4` 各 **+2px**（`space-1=6, space-2=10, space-3=14, space-4=18`），
  `space-5` 及以上不变（避免布局整体崩坏）。
- 禁止使用阶梯外的值（如 `13px`）；代码审查必须拦住。

### 5.4 字号阶梯（冻结）

| 令牌 | 基准值 | 行高 | 字重 | 用途 |
|---|---|---|---|---|
| `font-size-caption` | `11px` | `16px` | 400 | 角标、时间戳 |
| `font-size-small` | `12px` | `18px` | 400 | 辅助说明 |
| `font-size-body` | `14px` | `20px` | 400 | 正文（默认） |
| `font-size-body-strong` | `14px` | `20px` | 600 | 强调正文、列表主项 |
| `font-size-subtitle` | `16px` | `24px` | 500 | 卡片标题 |
| `font-size-title` | `20px` | `28px` | 600 | 页面标题 |
| `font-size-headline` | `24px` | `32px` | 600 | 对话框标题 |
| `font-size-display` | `32px` | `40px` | 700 | OOBE 大标题、空状态 |
| `font-size-mono` | `13px` | `19px` | 400 | 终端/代码 |

- 实际字号 = `round(基准值 × care.text_scale × (appearance.font_size / 14))`，结果**下限 10px、上限 48px**。
- 行高按比例同步缩放（`line-height = round(行高基准 × 同倍率)`），不得只放大字号导致文字挤在一起。
- 正文实际字号在关怀模式下 = `round(14 × 1.25) = 18px`（默认 `care.text_scale=1.25`）。

### 5.5 圆角（冻结）

| 令牌 | 值 | 用途 |
|---|---|---|
| `radius-none` | `0` | 直角（全屏、贴边窗口） |
| `radius-sm` | `4px` | 小控件、标签、进度条 |
| `radius-md` | `8px` | 输入框、按钮、列表项 |
| `radius-lg` | `10px` | 窗口圆角（与 `appearance.corner_radius` 默认一致） |
| `radius-xl` | `16px` | 卡片、通知、弹层 |
| `radius-pill` | `9999px` | 胶囊按钮、dock 指示器 |

- 窗口圆角实际值 = `appearance.corner_radius`（用户可调 0–24），令牌 `radius-lg` 只是默认来源。
- 全屏窗口圆角**强制 0**（见 EWMH 8.2 第 9 步）。

### 5.6 阴影（冻结）

| 令牌 | 值 | 用途 |
|---|---|---|
| `shadow-none` | `none` | 无阴影 |
| `shadow-sm` | `0 1px 2px rgba(23,72,60,0.10)` | 按钮、输入框 |
| `shadow-md` | `0 2px 8px rgba(23,72,60,0.14)` | 卡片、菜单 |
| `shadow-lg` | `0 8px 24px rgba(23,72,60,0.18)` | 窗口（未聚焦 ×0.6） |
| `shadow-xl` | `0 16px 48px rgba(23,72,60,0.24)` | 启动器、模态对话框 |
| `shadow-dock` | `0 -2px 12px rgba(23,72,60,0.16)` | dock（贴底时向上投） |

- 深色主题下阴影基色改用 `rgba(0,0,0,0.45)`，且 `shadow-lg`/`xl` 的模糊半径不变（深色下阴影更"实"是正常的）。
- `appearance.shadows = false` → 全部替换为 `shadow-none`（软件渲染省一次全屏混合）。
- 阴影**不参与**布局（不占空间）。

### 5.7 动画（冻结）

| 令牌 | 值 | 用途 |
|---|---|---|
| `duration-instant` | `0ms` | 无动画 |
| `duration-fast` | `120ms` | hover、按下、焦点框 |
| `duration-base` | `180ms` | 弹层出现、dock 显示、OSD |
| `duration-slow` | `260ms` | 对话框、启动器、页面切换 |
| `duration-slower` | `400ms` | 通知滑入、工作区切换 |
| `ease-standard` | `cubic-bezier(0.2, 0, 0, 1)` | 默认（快出慢入） |
| `ease-decelerate` | `cubic-bezier(0, 0, 0, 1)` | 元素进入 |
| `ease-accelerate` | `cubic-bezier(0.3, 0, 1, 1)` | 元素离开 |
| `ease-spring` | `cubic-bezier(0.34, 1.56, 0.64, 1)` | dock 缩放（轻微回弹） |

- **动画只允许改变 `opacity` 与 `transform`**（合成器可跳过重排）。禁止动画化 `width/height/margin/padding`（会触发布局重算，在 2 GB 机器上是灾难）。
- 例外：窗口 resize 由 WM 直接处理（不是 CSS 动画）。
- `appearance.animations = false` 或 `care.motion != "normal"` → 全部时长替换为 `0ms`（保留令牌名，值为 0，避免 CSS 失效）。
- 单次动画不得超过 `duration-slower`（400 ms）；超过视为体验缺陷。

### 5.8 尺寸与其他令牌

| 令牌 | 值 | 说明 |
|---|---|---|
| `size-icon-sm` | `16px` | 行内图标 |
| `size-icon-md` | `24px` | 按钮图标、顶栏图标 |
| `size-icon-lg` | `32px` | 列表图标 |
| `size-icon-xl` | `48px` | dock 默认图标（= `dock.icon_size` 默认值） |
| `size-control-height` | `32px` | 按钮/输入框高度 |
| `size-control-height-lg` | `40px` | 主要按钮 |
| `size-titlebar` | `32px` | 标题栏（= `appearance.titlebar_height` 默认值） |
| `size-topbar` | `32px` | 顶栏（= `topbar.height` 默认值） |
| `size-dock-item` | `48px` | dock 项（= `dock.icon_size`） |
| `size-focus-ring` | `2px` | 焦点框宽度（关怀模式 `3px`） |
| `size-hit-target-min` | `44px` | 最小可点击区（关怀模式强制生效） |
| `border-width` | `1px` | 常规边框 |
| `opacity-disabled` | `0.45` | 禁用态透明度 |
| `opacity-muted` | `0.70` | 次要内容 |
| `z-overlay-scrim` | `100` | 遮罩层 |
| `z-dock` | `200` | dock |
| `z-topbar` | `210` | 顶栏 |
| `z-launcher` | `300` | 启动器 |
| `z-osd` | `400` | OSD |
| `z-notification` | `500` | 通知 |
| `z-dialog` | `600` | 模态对话框 |
| `z-lockscreen` | `900` | 锁屏（最高，仅低于 greeter） |

- `z-*` 令牌只用于 SHELL 内部 GTK 层的叠放（`GtkFixed`/overlay），**不**映射到 X11 层级。
  X11 层级由 `_NET_WM_WINDOW_TYPE` 决定（见 EWMH 第 4 章）。这两套层级必须由同一份"意图表"生成，避免"CSS 里在通知上面、X11 里在通知下面"。

### 5.9 CSS 变量生成规则（冻结）

生成器输出格式：

```css
:root {
  /* 颜色 */
  --ming-color-canvas: #F4F7F3;
  --ming-color-accent: #2F8A7D;
  /* … */

  /* 间距 */
  --ming-space-1: 4px;
  --ming-space-2: 8px;
  /* … */

  /* 字号 */
  --ming-font-size-body: 14px;
  --ming-line-height-body: 20px;
  /* … */

  /* 圆角 / 阴影 / 动画 / 尺寸 */
  --ming-radius-lg: 10px;
  --ming-shadow-lg: 0 8px 24px rgba(23, 72, 60, 0.18);
  --ming-duration-base: 180ms;
  --ming-ease-standard: cubic-bezier(0.2, 0, 0, 1);
  --ming-size-icon-xl: 48px;
  --ming-z-notification: 500;
}

/* 主题作用域：明暗通过类切换，而不是替换整个文件 */
.ming-theme-dark {
  --ming-color-canvas: #121917;
  /* … 仅颜色令牌 */
}

/* 关怀模式：只覆盖被影响的令牌 */
.ming-care {
  --ming-font-size-body: 18px;
  --ming-line-height-body: 25px;
  --ming-size-icon-xl: 60px;
  --ming-duration-base: 0ms;
  --ming-size-focus-ring: 3px;
}
```

**规则**：

1. 命名：`--ming-<类别>-<名称>`，类别 ∈ `color`、`space`、`font-size`、`line-height`、`radius`、`shadow`、
   `duration`、`ease`、`size`、`border-width`、`opacity`、`z`。名称中的令牌名把 `.`/`_` 统一转成 `-`。
2. **所有**令牌必须输出（即使值为 `0` 或 `none`），保证 `var()` 永不落空。
3. 明暗差异**只**通过 `.ming-theme-dark` 类覆盖颜色令牌；尺寸/间距/动画不随主题变化。
4. 关怀模式通过 `.ming-care` 类覆盖（见第 5.10 节），**不**重新生成整套令牌——这样"开关关怀模式"只需切换一个类，无需重载文件。
5. 生成器必须是**纯函数**：`(settings, care, theme) → css`。同样的输入必须得到逐字节相同的输出（便于快照测试与 diff）。
6. 生成器必须在 50 ms 内完成（2 GB 机器）；超时则保留旧文件并记 warning。
7. `tokens.json` 与 `tokens.css` 必须由**同一次**生成产出，内容同源（`tokens.json` 是 `tokens.css` 的机器可读镜像）。
8. 生成失败（模板错误、非法值）→ **不覆盖**旧文件（保证桌面始终有一套可用令牌），并通过通知报错。
9. `@define-color` 兼容层：为仍使用 GTK3 语义色的第三方组件，额外输出
   `@define-color theme_bg_color var(--ming-color-canvas);` 等映射（写在 `tokens.css` 末尾）。

### 5.10 关怀模式（care mode）令牌覆盖表（冻结）

关怀模式是**一个开关**，影响下列令牌。倍率是**冻结默认值**，用户可在 `care.*` 中调整。

| 令牌类别 | 正常值 | 关怀模式值 | 倍率/规则 |
|---|---|---|---|
| `font-size-body` | `14px` | `18px` | ×`care.text_scale`（默认 1.25），`round()` |
| `font-size-small` | `12px` | `15px` | 同上 |
| `font-size-caption` | `11px` | `14px` | 同上 |
| `font-size-subtitle` | `16px` | `20px` | 同上 |
| `font-size-title` | `20px` | `25px` | 同上 |
| `font-size-headline` | `24px` | `30px` | 同上 |
| `font-size-display` | `32px` | `40px` | 同上 |
| `line-height-*` | 各自基准 | 同倍率 | 与字号同步，禁止只放大字号 |
| `size-icon-sm` | `16px` | `20px` | ×`care.icon_scale`（默认 1.25） |
| `size-icon-md` | `24px` | `30px` | 同上 |
| `size-icon-lg` | `32px` | `40px` | 同上 |
| `size-icon-xl` | `48px` | `60px` | 同上 |
| `size-dock-item` | `48px` | `60px` | 同上 |
| `size-control-height` | `32px` | `44px` | 取 `max(32×scale, 44)` |
| `size-control-height-lg` | `40px` | `52px` | 同上 |
| `size-hit-target-min` | `44px` | `48px` | +4px |
| `size-focus-ring` | `2px` | `3px` | +1px |
| `space-1` | `4px` | `6px` | +2px |
| `space-2` | `8px` | `10px` | +2px |
| `space-3` | `12px` | `14px` | +2px |
| `space-4` | `16px` | `18px` | +2px |
| `space-5` 及以上 | 不变 | 不变 | 保持整体布局稳定 |
| `border-width` | `1px` | `2px` | ×2（轮廓更清楚） |
| `duration-*` | `120–400ms` | `0ms` | `care.motion != "normal"` 时全部归零 |
| `opacity-disabled` | `0.45` | `0.60` | 禁用态也要看得见 |
| `opacity-muted` | `0.70` | `0.85` | 次要文字更清楚 |
| `color-text` | `#1B2320` | `#0E1412` | 对比度档 `high`：加深 |
| `color-text-muted` | `#5B6B64` | `#3D4A45` | 同上 |
| `color-border` | `#D7E4DE` | `#9FB5AC` | 同上 |
| `color-focus` | `#3AAE99` | `#0F8F78` | 同上（对白底 ≥ 4.5:1） |
| `color-danger` | `#C24B4B` | `#A32525` | 同上 |
| `color-success` | `#2E8B68` | `#1C6E50` | 同上 |
| 光标尺寸 | `24px` | `36px` | ×`care.cursor_scale`（默认 1.5） |
| 通知停留时间 | `5000ms` | `8000ms` | ×1.6（阅读更慢） |
| 双击间隔 | `400ms` | `600ms` | ×1.5 |
| dock 标签 | 不显示 | 显示 | `care.show_labels` |

**对比度档位（`care.contrast`）**

| 档位 | 文本/背景最小对比度 | 额外规则 |
|---|---|---|
| `normal` | 4.5:1 | 默认 |
| `high`（关怀模式默认） | 7:1 | 加深正文与边框；禁用 `transparency`（dock/顶栏改不透明） |
| `maximum` | 10:1 | 上述 + 纯黑文字 `#000000` / 纯白底 `#FFFFFF`；移除所有阴影与半透明；边框 3px |

- `care.contrast = high|maximum` 时**强制** `appearance.transparency = false` 的**效果**（不修改用户设置值，只在令牌层覆盖为不透明色）。
  这是"令牌层覆盖"而非"改设置"，避免用户关闭关怀模式后原设置丢失。

**关怀模式的实现约束**：

1. 开关 `care.enabled` 只切换 `.ming-care` 类（加上第 5.10 表里的覆盖），**不**重新生成令牌文件之外的东西。
2. 关怀模式**不得**隐藏任何功能入口（只放大、不删减）。唯一例外：`care.motion=none` 时动画时长为 0。
3. 关怀模式下，所有可点击元素必须 ≥ 48×48 px 的命中区（即使视觉尺寸更小，也要用透明 padding 撑开）。
4. 关怀模式必须在**所有**界面上生效：SHELL、设置、文件、商店、通知、锁屏、greeter、OOBE。
   greeter 在登录前无法读用户设置 → greeter 使用 `/etc/ming/care.default`（安装器写入）或上次登录用户的设置
   （从 `/var/lib/ming/last-care.json` 读取，由 `ming-session` 在注销时写入，仅含 `care.*` 与 `appearance.theme`，不含隐私数据）。
5. 关怀模式**不**影响：工作区数量、键位绑定、D-Bus 接口签名、EWMH 属性。它纯粹是呈现层。

### 5.11 令牌快照测试

- `tests/test_de_tokens.py` 必须对以下组合生成快照并逐字节比对：
  `(light, dark) × (care off, care on) × (accent teal, accent custom) × (animations on/off)` = 16 份。
- 生成器输出必须**确定**：不含时间戳、不含随机 ID、键按字母序。
- 快照更新必须走 PR 并在描述里贴出 diff 摘要（防止视觉回归悄悄溜过）。

---

## 6. 交叉校验清单（实现方准入）

| 检查 | 要求 |
|---|---|
| 原子写 | 用 `strace -e trace=rename,fsync` 验证每次保存都是 temp+rename |
| 未知字段 | 在 `settings.json` 里塞入 `"foo": {"bar": 1}` → 重启后字段仍在（不被删除） |
| 未知枚举 | `appearance.theme = "solarized"` → 回退 `auto`，记 warning，不崩溃 |
| 缺字段 | 删除 `dock.pinned` → 用默认值补齐并写回 |
| 损坏文件 | 截断 `settings.json` 到 10 字节 → 使用默认值启动 + 备份损坏文件 + 一次通知 |
| 迁移幂等 | 连续执行迁移 3 次，输出一致 |
| 范围校验 | 每个数值键测试 min-1 / min / max / max+1，边界行为与本文档一致 |
| 键位冲突 | 把 `window.close` 绑到 `<Super>`（已被 `launcher.toggle` 占用）→ `InvalidArgument` |
| 会话恢复 | 保存 5 窗口 → 注销 → 登录 → 5 窗口恢复且工作区正确 |
| 会话恢复（拓扑变化） | 保存后把分辨率从 1920×1080 改为 1280×720 → 窗口不越界 |
| 令牌确定 | 同输入生成两次，`sha256` 相同 |
| 关怀模式覆盖 | 开启后逐个比对 5.10 表中每个令牌的实测计算值 |
| 对比度 | `care.contrast=maximum` 下抽样 20 组前景/背景，对比度 ≥ 10:1 |
| 生效延迟 | 改 `appearance.accent` → 200 ms 内所有已开应用颜色变化，无需重启 |

---

**冻结声明**：本文件为冻结契约。字段、默认值、范围、令牌取值与关怀模式倍率均为冻结值；
变更必须提交提案并经 PM + 实现 owner 签署。实现方不得"顺手"新增未文档化的键，客户端不得依赖未列出的字段。
