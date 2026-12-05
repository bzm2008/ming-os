# `modules/03_desktop.sh` 拆分方案（Ming OS 26.5.0 · 新桌面）

> 状态：**方案（未执行）**。本文只描述怎么拆、按什么顺序拆、拆完门禁怎么改。
> 执行前请先读 §0 的三条硬约束——它们决定了"不能一次性切换"。
>
> 分析对象：`modules/03_desktop.sh` @ `cc87024`，**10791 行 / 422 KB / 215 个顶层函数 / 185 段 heredoc**。
> 所有行号均以该 commit 为准。

---

## 0. 三条硬约束（先看这个）

| # | 约束 | 后果 |
|---|---|---|
| 1 | **53 个测试文件 / 57 处引用** `modules/03_desktop.sh`（`grep -rl 03_desktop tests/`），其中大量是**读文件文本做 grep 断言**，不是行为测试 | 任何"把代码搬走"的动作都会让这批测试变红。它们不能由本方案作者改（`tests/` 属第三位同事） |
| 2 | 现有模块编号里 **04 空号**，`05_security_tools.sh` / `06_ota_update.sh` / `07_finalize.sh` / `08_settings_hub.sh` 被 31 个测试文件按**文件名字符串**引用 | 这四个文件**不能改名**；新模块只能用 04 与 09+ |
| 3 | `build_inputs_sha256()`（`build_onion_os.sh:340-430`）对整个 `modules/` 目录递归求哈希；`run_modules()`（`:1177-1195`）按数组顺序执行 | 新增模块会自动进哈希与 rsync（**无需改动**），但**顺序**必须显式写进数组 |

**结论**：拆分必须是 **"先加后减、双跑过渡、最后做文本割接"**，割接那一步必须和测试负责人同批完成。

---

## 1. 现状分类统计

### 1.1 宏观构成

| 类别 | 行数 | 占比 | 说明 |
|---|---:|---:|---|
| **heredoc 内联脚本/配置**（185 段，含每段的 `cat > ... <<'TAG'` 起始行） | 9413 | **87.2%** | 遍布全文件；最大单段 1205 行（`ming-session-healthcheck`，4844–6048） |
| 非 heredoc 的 shell 逻辑 + 函数定义 + 注释 + 空行 | 1379 | 12.8% | 其中 215 行是顶层函数定义；其余是流程控制、`install` 调用、注释与空行 |

> 复现命令见 §8。口径说明：`wc -l` 报 10791，按 `\n` 切分得到 10792 个片段
> （文件末尾有换行），下文行号一律用 `wc -l` 口径。

> 这是本文件真正的病根：**它不是"模块"，是 185 个 heredoc 的容器**。
> 拆分的实质是把这些 heredoc 变成独立文件（`desktop/` 里的源码 + `assets/` 里的脚本），
> 而不是把它们从 1 个 .sh 挪到 4 个 .sh。

### 1.2 按职责分区（覆盖全 10791 行，无遗漏）

> **命名说明**：本节用**逻辑名** `03_graphics` / `04_wm` / `05_shell` / `06_tools` 表达职责分组
> （与题面一致）。但 `05` / `06` 这两个编号在现有 `modules/` 里已被 `05_security_tools.sh` /
> `06_ota_update.sh` 占用，所以**实际落地的文件名**是 `03_graphics.sh` / `04_wm.sh` /
> **`09_shell.sh`** / **`10_tools.sh`**——映射见 §2.1。下文凡出现 `05_shell` 即指 `09_shell.sh`，
> `06_tools` 即指 `10_tools.sh`。

| 行区间 | 行数 | 内容 | 归属新模块 |
|---|---:|---|---|
| 1–15 | 15 | 文件头注释 | `03_graphics`（作头） |
| 16–24 | 9 | `set -uo pipefail` + 品牌色常量 | `03_graphics` |
| 25–67 | 43 | `install_ota_target_guard`（Calamares OTA 目标守卫） | `06_tools` |
| 68–149 | 82 | `install_ming_settings`（`ming-settings` / `ming-display-control` / `ming-control-center` + `xfce4-display-settings` 兼容壳） | `06_tools` |
| 150–284 | 135 | `cleanup_retired_ming_entries`（退役入口清理、`ming-migrate-all-disks`、`ming-dock-only-init`） | `06_tools` |
| 285–306 | 22 | `hide_trimmed_xfce_entries`（隐藏 Xfce 菜单项） | `06_tools`（Xfce 项随 `04_wm` 退役） |
| 307–322 | 16 | `configure_user_templates` | `06_tools` |
| **323–1177** | **855** | `install_ming_shell_components`：28 个资产安装 + 4 个 heredoc 包装器（`ming-app-library` / `ming-package-installer` / `ming-appimage-run` / `ming-appimage-install-gui` / `ming-authorized-action` / `ming-status-widget-toggle` / `ming-refresh-desktop-state`） | **`05_shell`**（store/toolbox 相关分支 → `06_tools`） |
| 1178–1264 | 87 | `install_ming_files`（`ming-files` 包装器 + `.desktop`） | `06_tools` |
| 1265–1415 | 151 | `configure_hidpi_autoscale`（`ming-scale` + memory-profile + autostart） | `03_graphics` |
| 1416–1828 | 413 | `generate_ming_icons`（品牌 SVG 图标生成，纯 heredoc） | `03_graphics` → `desktop/design/icons/` |
| 1829–1899 | 71 | `generate_squircle_icons` | `03_graphics` → `desktop/design/icons/squircle/` |
| 1900–2143 | 244 | `install_ming_mint_icon_set` + `configure_ming_mint_theme` + `configure_ming_mint_dock_profile` + `configure_ming_mint_desktop_icons` | `03_graphics`（dock profile 分支 → `05_shell`） |
| 2144–2705 | 562 | `install_themes`（Arc-Darker / Ming-Glass / Ming-Dark + **`xfce-notify-4.0/gtk.css`** + **`xfwm4/themerc`**） | `03_graphics`（Xfce 两个子目录**删除**） |
| 2706–2842 | 137 | `setup_wallpaper`（多分辨率 SVG/PNG） | `03_graphics` |
| 2843–2998 | 156 | `configure_xfce_panel`（顶栏 `xfce4-panel.xml` + whiskermenu） | `05_shell` → **废弃**（顶栏由 `ming-shell` 自绘） |
| 2999–3000 | 2 | Plank 段落标题（无内容） | 删除 |
| **3001–3560** | **560** | `install_ming_window_runtime` + `ming-window-control`（`xfwm4 --replace`）+ `ming-desktop-healthcheck` + `ming-window-manager-watchdog` | **`04_wm`** |
| 3561–3737 | 177 | `ming-phone-desktop-watchdog` + `start_phone_desktop` | `05_shell` |
| 3738–4217 | 480 | `configure_plank_dock` + `_plank_launcher`（277 行）+ `start_ming_dock` + `ming-dock-watchdog` | `05_shell` → **废弃**（dock 自研） |
| 4218–4641 | 424 | plank 设置迁移 + `start_plank` + 健康探测 + `reserve_bottom_workarea` | `05_shell` → **废弃** |
| 4642–4719 | 78 | `run_one_shot` + `retire_legacy_desktop_surfaces` | `06_tools` |
| 4720–4838 | 119 | `configure_ming_taskbar`（GTK3 任务栏 + toggle + watchdog） | `05_shell` → 并入自研 dock |
| **4839–6052** | **1214** | `configure_session_healthcheck`：**唯一常驻协调器**（启动顺序、去重、picom 起停、metrics、协调锁）。内含 1205 行 heredoc | **`04_wm`** → 重写为 `ming-session` |
| 6053–6645 | 593 | `configure_ming_shell`（`ming-control-center` / `ming-terminal` / `ming-power-action` / `ming-lock` / `ming-status-center` / `ming-app-library` 入口） | `06_tools`（power/lock → `04_wm`） |
| 6646–7176 | 531 | `run_progress`（347 行）+ `sync_apps` + `ming-helper` + `ming-desktop-organizer` | `06_tools` |
| 7177–7196 | 20 | `ensure_wps_office`（旧入口迁移） | `06_tools` |
| 7197–7465 | 269 | `configure_picom`（3 份 `picom.conf` + `ming-picom` 包装器 + 8 类后端探测） | `04_wm` → **废弃**（自研合成） |
| 7466–7491 | 26 | `configure_notification_filter`（通知降噪） | `05_shell` |
| 7492–7529 | 38 | `configure_thunar_uca`（右键菜单） | `06_tools` |
| 7530–7680 | 151 | `deploy_release_readme`（发布说明 / 给 AI 的提示词） | **留 `07_finalize`**（非桌面域） |
| 7681–7949 | 269 | `configure_autostart`（8 个 `autostart/*.desktop`） | `05_shell` |
| 7950–8207 | 258 | `setup_welcome_wizard`（`ming-welcome`） | `06_tools` |
| 8208–8423 | 216 | `setup_account_oobe`（`ming-oobe-account`） | `06_tools` |
| 8424–8571 | 148 | `configure_simplified_menus`（`ming-create-item` + Thunar 菜单） | `06_tools` |
| **8572–10011** | **1440** | Live/Calamares 安装器域：`deploy_live_installer`（8574–9381，含 Calamares `settings.conf` 两段大 heredoc）、`is_live_or_installer`、`show_preflight_error`、`choose_install_mode`、`auto_select_blank_ab`、`is_live_environment`、`is_installer_boot`、`prepare_installer_disks` | **`06_tools` 的安装器子域**（建议再拆独立模块，见 §2.4） |
| 10012–10370 | 359 | `configure_xfce_settings`（`xfwm4.xml` / `xfce4-desktop.xml` / `xsettings.xml` / `xfce4-screensaver.xml` / `xfce4-keyboard-shortcuts.xml` / `whiskermenu-1.rc`） | `04_wm` → **全部废弃** |
| 10371–10542 | 172 | `configure_appearance_enforcer`（`ming-apply-appearance` 登录期自愈） | `04_wm` → 重写为 `ming-session` 的 restore |
| 10543–10749 | 207 | `configure_touch_input` + `ming-touch-session` + Onboard 虚拟键盘 | `06_tools` |
| 10750–10791 | 42 | `main()`（30 个函数调用） | 拆成 4 个 `main()` |

### 1.3 汇总

| 目标模块 | 行数 | 占比 | 主要行区间 |
|---|---:|---:|---|
| `03_graphics`（图形/字体/主题/壁纸/图标） | 1578 | 14.6% | 1265–2842 |
| `04_wm`（WM + 合成 + 会话 + 登录） | 2574 | 23.9% | 3001–3560、4839–6052、7197–7465、10012–10542 |
| `09_shell`（逻辑名 `05_shell`；shell + dock + 通知 + OSD + 启动器） | 2506 | 23.2% | 323–1177、2843–2998、3561–4641、4720–4838、7466–7491、7681–7949 |
| `10_tools`（逻辑名 `06_tools`；标准工具 + 设置 + OOBE + 触屏） | 2474 | 22.9% | 25–322、1178–1264、4642–4719、6053–7176、7177–7196、7492–7529、7950–8571、10543–10749 |
| 安装器域（建议独立模块，见 §2.4） | 1440 | 13.3% | 8572–10011 |
| 留在 `07_finalize`（`deploy_release_readme`） | 151 | 1.4% | 7530–7680 |
| 文件头 + `set -u` + 品牌色常量 | 24 | 0.2% | 1–24 |
| `main()` 骨架（拆成 4 个） | 42 | 0.4% | 10750–10791 |
| 删除（Plank 空段标题） | 2 | 0.0% | 2999–3000 |
| **合计** | **10791** | **100%** | 覆盖全文件，无遗漏 |

---

## 2. 模块划分与重编号

### 2.1 编号冲突分析

现有编号：`01_base` `02_apps` `03_desktop` **（04 空号）** `05_security_tools` `06_ota_update` `07_finalize` `08_settings_hub`。

题面要求拆成 `03_graphics` / `04_wm` / `05_shell` / `06_tools`，但 **05 和 06 已被占用**。

**推荐方案（零改名）**：

```
modules/
├── 01_base.sh              （不动）
├── 02_apps.sh              （不动）
├── 03_graphics.sh          ← 新：03_desktop.sh 的图形/主题/字体/壁纸
├── 03_desktop.sh           ← 迁移期保留为"薄壳"，割接完成后删除（见 §6）
├── 04_wm.sh                ← 新：用掉 04 空号（WM + 合成 + 会话 + 登录）
├── 05_security_tools.sh    （不动，31 个测试文件按名引用）
├── 06_ota_update.sh        （不动）
├── 07_finalize.sh          （不动）
├── 08_settings_hub.sh      （不动）
├── 09_shell.sh             ← 新：shell + dock + 通知 + OSD + 启动器
└── 10_tools.sh             ← 新：标准工具 + 设置 + 安装器集成
```

`run_modules()` 的新顺序（`build_onion_os.sh:1177-1185`）：

```bash
local modules=(
    "01_base.sh"
    "02_apps.sh"
    "03_graphics.sh"        # 新：必须在 02 之后（字体/主题要等 GTK4 装好）
    "04_wm.sh"              # 新
    "05_security_tools.sh"  # 不动
    "06_ota_update.sh"      # 不动
    "08_settings_hub.sh"    # 不动
    "09_shell.sh"           # 新：shell 依赖 settings_hub 装好的 GTK4 组件
    "10_tools.sh"           # 新
    "07_finalize.sh"        # 必须最后（skel 固化）
)
```

**为什么 09/10 排在 05/06/08 之后而不是紧接 04**：四个存量模块的**相对顺序**被测试断言死锁
（`tests/test_release_gate.py:614-617` 断言 `02<03`；`:619-650` 断言 `03<06`、`06<08`、`08<07`；
`tests/test_security_control.py:294-300` 断言 `05<06`、`05<08`）。把新模块插在 `08` 与 `07` 之间，
**所有既有断言仍然成立**，不需要改动任何测试。

**不推荐的方案**：`03a_*` / `03b_*` 后缀——`run_modules` 数组、`rsync` 通配、`chmod +x *.sh`
都能容忍，但现有测试用 `"03_desktop.sh"` 精确字符串匹配，加后缀等于换名，同样触发 57 处改动。

### 2.2 各模块职责边界（一句话）

| 模块 | 负责 | 不负责 |
|---|---|---|
| `03_graphics.sh` | 依赖包、字体、图标、主题 CSS、壁纸、HiDPI 缩放 | 任何进程的启动、任何窗口行为 |
| `04_wm.sh` | `ming-wm` 二进制落位、`ming-session` 落位、greetd + `ming-greeter` 配置、systemd user unit、会话自启动编排 | 画任何 UI |
| `09_shell.sh` | `ming-shell` 落位、通知守护注册、OSD、启动器、dock 的 `.desktop` 与 autostart | 写 root 的 `_NET_*`、改配置文件 |
| `10_tools.sh` | settings / files / store / terminal / launcher 五个标准工具的落位与集成、Thunar 菜单、OOBE/欢迎向导、安装器集成 | 桌面壳与窗口管理 |

### 2.3 迁移时的物理位置

新模块**只做落位（install/copy）+ 配置**，不再内联 heredoc 脚本。
脚本本体迁到 `desktop/`（源码）与 `assets/`（运行期脚本），模块里只留
`install -m 0755 "${asset_dir}/xxx" /usr/local/bin/xxx` 这种一行式调用。

**验收指标**：拆完后 `modules/0[3-9]*.sh` 与 `modules/10*.sh` 里
`grep -cE 'cat > /usr/local/(bin|sbin)/'` 必须为 **0**（现在是 **55 处**，覆盖 50 个不同的目标文件）。

### 2.4 关于 §1.2 里那 1440 行安装器代码

`8572-10011`（`deploy_live_installer` / `choose_install_mode` / `prepare_installer_disks`）
**不属于桌面域**，是 Live/Calamares 安装器。硬塞进 `06_tools` 会让 `06_tools` 也变成垃圾场。

建议在 `10_tools.sh` 之后再拆一个 **`11_installer.sh`**（同样用空号，不改名任何存量文件），
把它从 `06_tools` 里再摘出去。本方案的第一阶段先不拆它，留在 `06_tools` 里，
等桌面三件套稳定后再做（见 §6 阶段 6）。

---

## 3. 88 个 `ming-*` 入口点处置

### 3.1 先对账：到底是 88 还是 92

实测（`grep -oE '/usr/local/(bin|sbin)/ming-[a-z0-9.-]+'` 去重）：

| 口径 | 数量 |
|---|---:|
| `/usr/local/bin/ming-*` 路径 | 75 |
| `/usr/local/sbin/ming-*` 路径 | 15 |
| **路径合计**（`ming-android-runtime`、`ming-package-installer` 在 bin 与 sbin 各一份） | **90** |
| **去重命令名** | **88** |
| 其中 **由 `03_desktop.sh` 亲手创建**（heredoc 或 `install`） | **78 路径 / 76 名** |
| 只在 `03_desktop.sh` 里被**引用**、实际由别的模块安装 | **12 名** |
| `ming-*.desktop` 应用项（不含命令） | 38 个 basename，其中 11 个没有同名命令 |
| 额外：`/usr/local/lib/ming-os/` 下的库文件（`${lib_dir}` 写入） | 11 个（`ming-agent-core.py`、`ming-android-runtime.py`、`ming-device-control.py`、`ming-files-model.py`、`ming-files.py`、`ming-notifications.py`、`ming-settings-backend`、`ming-shell-common.py`、`ming-store-core.py`、`ming-ui-tokens.py`、`ming-wine-installer.py`）+ 1 个非 ming 前缀（`xfce4-display-settings.real`） |

**关于"92"**：无法从代码里复现 92 这个精确数字。三种可能的口径分别是
**90**（`/usr/local/{bin,sbin}` 路径数）、**88**（去重命令名）、**99**（88 + 11 个 `ming-*.desktop`
应用项）。本方案以**可复现的 88 个命令名**为基准（§8 给了可复现命令），
下表逐条列出全部 88 个，无遗漏、无重复。

> 12 个"只在 `03_desktop.sh` 里被引用、实际由别的模块创建"的入口
> （`ming-admin-bootstrap`、`ming-broadcom-driver`、`ming-disk-hub`、`ming-fix-partition-types`、
> `ming-install-bootloader`、`ming-install-wechat`、`ming-install-wps`、`ming-radio-repair`、
> `ming-surface-support`、`ming-update-gui`、`ming-wechat`、`ming-wechat-web`，
> 分别由 `01_base.sh` / `02_apps.sh` / `07_finalize.sh` 安装）同样列在下表，
> 处置一律"保留"，但归属模块按创建者走，不归本方案。

### 3.2 处置统计

| 处置 | 数量 | 含义 |
|---|---:|---|
| **废弃（A）** | **27** | 新桌面架构里没有对应物，随 `04_wm` / `09_shell` 落地后从镜像移除，并加进 R4 门禁的 `require_absent` |
| **迁到 `desktop/`（B）** | **12** | 功能保留，实现改写为新桌面组件（C11 或 Python+GTK4），不再以 heredoc 存在 |
| **保留（C）** | **49** | 与桌面架构无关（硬件/安装器/OTA/商店/工具/Agent），原地不动或换模块归属 |
| 合计 | **88** | 与 §3.1 的去重命令名总数一致 |

其中 **27 个废弃项里有 9 个是常驻进程**：
`ming-session-healthcheck`、`ming-window-manager-watchdog`、`ming-desktop-healthcheck`、
`ming-dock-watchdog`、`ming-plank-watchdog`、`ming-taskbar-watchdog`、
`ming-phone-desktop-watchdog`、`ming-desktop-organizer-session`、`ming-picom`。
这是 2GB 内存地板最直接的收益——会话内常驻进程从 ~9 个降到 3 个
（`ming-session` / `ming-wm` / `ming-shell`）。

### 3.3 分类处置表（88 个命令名，逐条列出，无遗漏）

#### A 组 · 会话/启动/健康（18 → 废弃 12 / 迁 2 / 保留 4）

| 入口 | 现状 | 处置 | 理由 |
|---|---|---|---|
| `ming-session-healthcheck` | 1214 行 heredoc 的唯一常驻协调器：启动顺序、picom 起停、去重、metrics、协调锁 | **废弃（A）** | 职责被 `ming-session` 完整取代（契约 ipc-summary §3 冻结了启动顺序） |
| `ming-session-profile` | 会话状态 JSON 读写 | **迁到 `desktop/`（B）** | 成为 `ming-settings` 的 session section + `session.json`（config-schema §4） |
| `ming-window-control` | 调 `xfwm4 --replace` + `wmctrl` 操作窗口 | **废弃（A）** | 窗口操作变成 `ming-wm` 的 X11/D-Bus 请求；`xfwm4` 从装机系统消失 |
| `ming-window-manager-watchdog` | 每 10s 探 `_NET_SUPPORTING_WM_CHECK`，失败 3 次重启 WM | **废弃（A）** | `ming-session` 的监督循环接管（ipc-summary §3 t≈1.5s 起） |
| `ming-desktop-healthcheck` | 汇总窗口/桌面/任务栏健康 JSON | **废弃（A）** | 状态改由 `Session1.Status` / `Shell1.Ready` 提供 |
| `ming-desktop-organizer` | 生成桌面图标、同步 phone-desktop | **废弃（A）** | 桌面图标由 `ming-shell` 的 desktop 层负责 |
| `ming-desktop-organizer-session` | organizer 的 `--watch` 常驻壳 | **废弃（A）** | 同上 |
| `ming-desktop-sync-once` | 一次性桌面同步后自删 | **废弃（A）** | 同上 |
| `ming-refresh-desktop-state` | 刷新 `.desktop` 缓存与 mimeinfo | **保留（C）** | `desktop-file-utils` 的包装，与桌面架构无关；迁 `10_tools` |
| `ming-refresh-dock-launchers` | 重新生成 dock 启动项文件 | **废弃（A）** | dock 改为 `shell.json` 驱动，不再有 launcher 文件 |
| `ming-apply-appearance` | 登录期自愈壁纸/主题/dock/picom | **废弃（A）** | 拆成 `ming-session` 的 restore + `ming-shell` 启动即就位 |
| `ming-apply-wallpaper` | 逐显示器套壁纸（xrandr + xfdesktop） | **废弃（A）** | `ming-shell` desktop 层直接画壁纸 |
| `ming-scale` | HiDPI 自动缩放（含 memory-profile） | **保留（C）** | 缩放策略与桌面架构无关；迁 `03_graphics` |
| `ming-mint-dock-profile` | 写 plank dock 配置 | **废弃（A）** | plank 整体退役 |
| `ming-dock-only-init` | "仅 dock" 模式初始化 | **废弃（A）** | 新桌面没有"仅 dock"概念 |
| `ming-screensaver-after-oobe` | OOBE 后关闭屏保 | **保留（C）** | OOBE 域，迁 `10_tools` |
| `ming-touch-session` | 触屏手势会话壳 | **迁到 `desktop/`（B）** | 手势归 `ming-wm` 的 input 层（ewmh-matrix §1） |
| `ming-onboard-defaults` | Onboard 虚拟键盘默认配置 | **保留（C）** | 输入法与桌面架构无关；迁 `10_tools` |

#### B 组 · Dock/任务栏/桌面壳（14 → 废弃 12 / 迁 1 / 保留 1）

| 入口 | 现状 | 处置 | 理由 |
|---|---|---|---|
| `ming-dock` | plank 时代的 dock 壳（heredoc） | **废弃（A）** | 由 `ming-shell` 的 dock 层取代 |
| `ming-dock-watchdog` | dock 存活看门狗 | **废弃（A）** | 同上 |
| `ming-plank-watchdog` | plank 健康探测 + 重启 + workarea 预留 | **废弃（A）** | plank 整体退役 |
| `ming-taskbar` | GTK3 底部任务栏（`assets/ming-taskbar.py`） | **废弃（A）** | 由 `ming-shell` 的 dock 取代 |
| `ming-taskbar-toggle` | 任务栏显隐切换 | **废弃（A）** | 同上 |
| `ming-taskbar-watchdog` | 任务栏看门狗（R4 门禁 3 处断言） | **废弃（A）** | 同上 |
| `ming-phone-desktop` | 手机式桌面（`InteractionState` / `LaunchFeedbackOverlay`） | **废弃（A）** | 由 `ming-shell` 的 desktop + launcher 取代 |
| `ming-phone-desktop-watchdog` | 手机桌面看门狗（R4 门禁 2 处断言） | **废弃（A）** | 同上 |
| `ming-app-drawer` | 抽屉式应用列表 | **废弃（A）** | 并入 `ming-shell` 的 launcher |
| `ming-app-library` | `ming-app-drawer --toggle` 的兼容壳 | **废弃（A）** | 同上 |
| `ming-status-center` | 状态中心浮层 | **废弃（A）** | 并入 `ming-shell` 顶栏托盘区 |
| `ming-status-widget-toggle` | 状态组件显隐（已在 R4 `require_absent` 里） | **废弃（A）** | 同上 |
| `ming-launch` | 启动代理（`LaunchRequest`） | **迁到 `desktop/`（B）** | `ming-shell` 的启动路径 + `Shell1` 接口（dbus-api §1） |
| `ming-welcome` | 欢迎向导（zenity/GTK） | **保留（C）** | OOBE 域，与桌面架构无关；迁 `10_tools` |

#### C 组 · WM/合成（1 → 废弃 1 / 迁 0 / 保留 0）

| 入口 | 现状 | 处置 | 理由 |
|---|---|---|---|
| `ming-picom` | 8 类后端探测的 picom 包装器（3 份 `picom.conf`） | **废弃（A）** | 自研合成器与 WM 同进程，picom 整体退役 |

#### D 组 · 设置/外观/硬件（9 → 废弃 1 / 迁 4 / 保留 4）

| 入口 | 现状 | 处置 | 理由 |
|---|---|---|---|
| `ming-settings` | 唯一设置中心（GTK4/libadwaita，`assets/ming-settings.py`） | **迁到 `desktop/`（B）** | 新桌面的唯一设置入口（dbus-api §3 `Settings1`） |
| `ming-control-center` | `ming-settings` 的旧包装（heredoc） | **废弃（A）** | "一个设置中心"不允许两个入口 |
| `ming-display-control` | 显示控制后端（xrandr 确认/回滚/软件亮度） | **迁到 `desktop/`（B）** | 并入 `ming-settings` 显示页，作为后端能力 |
| `ming-appearance-control` | 外观控制后端 | **迁到 `desktop/`（B）** | 并入 `ming-settings` 外观页 |
| `ming-files` | 文件管理器包装器（`ming-files.py` + model） | **迁到 `desktop/`（B）** | 标准工具之一 → `desktop/apps/files/` |
| `ming-device-control` | 设备亮度/后端重放 | **保留（C）** | 与桌面架构无关，保留 |
| `ming-audio-session` | 音频会话修复守护 | **保留（C）** | 同上 |
| `ming-hardware-status` | 硬件诊断 JSON（xorg_backend/vaapi 等） | **保留（C）** | 同上 |
| `ming-storage-status` | 存储状态 JSON | **保留（C）** | 同上 |

#### E 组 · 应用/商店/工具（16 → 废弃 0 / 迁 5 / 保留 11）

| 入口 | 现状 | 处置 | 理由 |
|---|---|---|---|
| `ming-store` | 应用商店（`assets/ming-store.py`） | **迁到 `desktop/`（B）** | 标准工具之一 → `desktop/apps/store/`（dbus-api §4 `Store1`） |
| `ming-store-control` | polkit 提权的 store 后端（system 侧） | **保留（C）** | 保留（system 侧后端，不属 UI） |
| `ming-terminal` | 终端包装器（heredoc） | **迁到 `desktop/`（B）** | 标准工具之一 → `desktop/apps/terminal/` |
| `ming-notifications` | 通知守护（`parse_notification_log`） | **迁到 `desktop/`（B）** | `ming-shell` 的 notifications 层（dbus-api §6） |
| `ming-lock` | 锁屏（heredoc） | **迁到 `desktop/`（B）** | `ming-shell` 的锁屏层（dbus-api §7） |
| `ming-power-action` | 关机/重启/挂起（heredoc） | **迁到 `desktop/`（B）** | `ming-session`（ipc-summary §8 判断 4：只有 session 能执行） |
| `ming-create-item` | Thunar 右键"新建启动项" | **保留（C）** | 文件管理器集成，保留 |
| `ming-toolbox` | 兼容性工具箱（Wine/AppImage/Android 入口） | **保留（C）** | 保留 |
| `ming-package-installer` | deb 安装 GUI 后端（bin + sbin 各一份） | **保留（C）** | 保留 |
| `ming-appimage-installer` | AppImage 安装后端 | **保留（C）** | 保留 |
| `ming-appimage-install-gui` | 上面那个的 GUI 壳 | **保留（C）** | 保留 |
| `ming-appimage-run` | AppImage 运行包装 | **保留（C）** | 保留 |
| `ming-wine-installer` | Wine 安装后端 | **保留（C）** | 保留 |
| `ming-wine-runtime` | Wine 运行期（system 侧） | **保留（C）** | 保留 |
| `ming-android-runtime` | Waydroid 运行期（bin + sbin 各一份） | **保留（C）** | 保留 |
| `ming-helper` | zenity 菜单动作分发器（整理桌面/修显示/清微信缓存/内存信息等） | **保留（C）** | 保留，但**必须改**：它的 `repair-display` 分支调 `ming-apply-appearance`（已废弃）、`organize-desktop` 调 `ming-desktop-organizer`（已废弃）。这两条分支随阶段 5/6 改调 `ming-settings` / `ming-shell`。调用方是 `assets/ming-settings.py:3683`（`run_helper(["ming-helper", "repair-display"])`），改分支时不能改接口名 |

#### F 组 · Agent/AI（4 → 废弃 0 / 迁 0 / 保留 4）

| 入口 | 现状 | 处置 | 理由 |
|---|---|---|---|
| `ming-agent` | Agent 主入口 | **保留（C）** | 独立子系统（`docs/superpowers/specs/2026-09-25-ming-agent-runtime-design.md`），与桌面壳解耦 |
| `ming-agent-bridge` | Agent 桥接 | **保留（C）** | 同上 |
| `ming-agent-core` | Agent 核心库（bin + lib 各一份） | **保留（C）** | 同上 |
| `ming-agent-runtime` | Agent 运行时 | **保留（C）** | 同上 |

#### G 组 · 安装器/Live/Calamares（25 → 废弃 0 / 迁 0 / 保留 25）

| 入口 | 现状 | 处置 | 理由 |
|---|---|---|---|
| `ming-admin-bootstrap` | 管理员账户引导 | **保留（C）** | 安装器域，不随桌面更换 |
| `ming-authorized-action` | polkit 授权动作分发 | **保留（C）** | 同上 |
| `ming-broadcom-driver` | Broadcom 无线驱动处理 | **保留（C）** | 同上 |
| `ming-calamares-launcher` | Calamares 单实例启动（`flock -n 9`） | **保留（C）** | 同上 |
| `ming-calamares-preflight` | 安装前预检 | **保留（C）** | 同上 |
| `ming-disk-hub` | 磁盘管理入口 | **保留（C）** | 同上 |
| `ming-fix-partition-types` | 分区类型修复 | **保留（C）** | 同上 |
| `ming-install-bootloader` | 引导器安装 | **保留（C）** | 同上 |
| `ming-install-disable-locking` | 安装期解除锁定 | **保留（C）** | 同上 |
| `ming-install-mode` | 安装模式（sbin） | **保留（C）** | 同上 |
| `ming-install-mode-chooser` | 安装模式选择 UI | **保留（C）** | 同上 |
| `ming-install-wechat` | 微信安装（安装器入口） | **保留（C）** | 同上 |
| `ming-install-wps` | WPS 安装 | **保留（C）** | 同上 |
| `ming-installer-session` | Live 安装器会话（现用 `xfwm4 --replace`） | **保留（C）** | 同上；阶段 4 后 WM 命令改 `ming-wm`，但装机系统不装 xfwm4 |
| `ming-installer-verify` | 安装介质校验 | **保留（C）** | 同上 |
| `ming-live-installer` | Live 安装器入口 | **保留（C）** | 同上 |
| `ming-live-installer-root` | Live 安装器 root 侧 | **保留（C）** | 同上 |
| `ming-live-notice` | Live 环境提示窗 | **保留（C）** | 同上 |
| `ming-migrate-all-disks` | 磁盘迁移 | **保留（C）** | 同上 |
| `ming-oobe-account` | OOBE 账户向导 | **保留（C）** | 同上（OOBE 域） |
| `ming-radio-repair` | 无线/射频修复 | **保留（C）** | 同上 |
| `ming-surface-support` | Surface 设备支持 | **保留（C）** | 同上 |
| `ming-update-gui` | OTA 更新 GUI | **保留（C）** | 同上（与 `06_ota_update` 协同） |
| `ming-wechat` | 微信启动包装 | **保留（C）** | 同上 |
| `ming-wechat-web` | 网页版微信 | **保留（C）** | 同上 |

#### H 组 · 库（1 → 废弃 1 / 迁 0 / 保留 0）

| 入口 | 现状 | 处置 | 理由 |
|---|---|---|---|
| `ming-shell-common` | `DesktopEntry` 等共享库（bin + lib 各一份 `.py`） | **废弃（A）** | 由 `desktop/lib/` 的 `libming-ui` 取代；`DesktopEntry` 迁入 `ming-desktop-entry.c` |
### 3.4 处置后的数字

- 镜像里 `ming-*` 入口：**88 → 61**（27 个废弃移除；12 个迁到 `desktop/` 后
  以新实现存在，其中 `ming-settings` / `ming-files` / `ming-store` / `ming-terminal` / `ming-launcher`
  五个保留原名作为标准工具入口）
- **净删除 27 个**，其中 **9 个是常驻守护/看门狗 + 合成器**（见 §3.2 列表）
- 会话内常驻进程：**~9 → 3**（`ming-session` / `ming-wm` / `ming-shell`）
- 安装期 heredoc 落位点：**55 → 0**（全部改为 `install -m` 一行式，脚本本体进 `desktop/` 或 `assets/`）

## 4. `build_onion_os.sh` 必须同步改的位置

| 行号 | 内容 | 是否必改 | 改法 |
|---|---|---|---|
| **1180** | `run_modules()` 数组里的 `"03_desktop.sh"` | **必改** | 换成 §2.1 的新数组（新增 `03_graphics` / `04_wm` / `09_shell` / `10_tools`，`03_desktop.sh` 在割接前保留） |
| **1815** | `source_settings_block(source_root / "modules/03_desktop.sh", "cat > /etc/calamares/settings.conf <<'SETTINGS'\n", ...)` | **必改** | 这两个 heredoc（`03_desktop.sh:8669` 与 `:8951`）随 `deploy_live_installer` 迁到 `10_tools.sh`（或未来的 `11_installer.sh`）后，路径要跟着改 |
| **1820** | 同上，`"cat > /etc/calamares/settings.conf << 'STATICCALASETTINGS'\n"` | **必改** | 同上 |
| 1079–1081 | `rsync "${MODULES_DIR}/" → chroot:/tmp/ming-build/modules/` | 不改 | 目录级同步，新模块自动带上 |
| 1085 | `chmod +x "${CHROOT_DIR}/tmp/ming-build/modules/"*.sh` | 不改 | 通配 |
| 365–370 | `build_inputs_sha256()` 的 `find "${MODULES_DIR}" ...` | 不改 | 递归哈希，新模块自动进哈希（**注意：这会让新模块一落地就使旧 checkpoint 失效**，属于预期行为） |
| 453 | 主机侧 `for tool in debootstrap mksquashfs xorriso grub-mkimage` | 视情况 | 若在**主机**侧编 `desktop/wm` 才需要加 `meson ninja`；本方案在 **chroot 内**编译，不改 |
| 2379 | `if build_identity.get("version") != "26.4.2":` | 视情况 | 26.5.0 版本号提升时改；与拆分无直接关系 |
| 3903 | R4 门禁里的 `lib/systemd/system/lightdm.service` | **必改** | 见 §5 第 17 条 |

**另外 3 处不在 `build_onion_os.sh` 但会被顺序变更打破**（属第三位同事，本方案只列出）：

- `tests/test_release_gate.py:614-617`（`test_resume_replays_apps_before_desktop`）— `02_apps.sh` < `03_desktop.sh`
- `tests/test_release_gate.py:619-650`（`test_resume_settles_every_module_and_rejects_dpkg_audit_output`）— `03_desktop.sh` < `06_ota_update.sh` < `08_settings_hub.sh` < `07_finalize.sh`
- `tests/test_security_control.py:294-300`（`test_main_build_runs_security_module_before_ota_and_settings`）— `05_security_tools.sh` < `06_ota_update.sh`、`< 08_settings_hub.sh`

§2.1 的排序**刻意保持这些断言成立**（新模块插在 08 与 07 之间），所以这 3 处**不需要改**——
前提是 `03_desktop.sh` 这个名字在数组里一直存在到割接完成。

---

## 5. R4 门禁（`validate_r4_compatibility`，`build_onion_os.sh:2350`–`:3990`）替换清单

函数结构：`:2350` 起 → `:2352` 调 `validate_required_desktop_runtime`（`:2123-2348`）→
`:2353` 起内嵌 Python（到 `:3959` 的 `PY`）→ `:3965-3973` systemd-analyze →
`:3975-3988` AVX 指令扫描 → `:3990` 函数结束。

### 5.1 必须替换的 Xfce/picom/plank 硬编码断言

| # | 行号 | 现状（硬编码） | 替换为 |
|---|---|---|---|
| 1 | **2863–2866** | `require_file("usr/local/bin/ming-taskbar-watchdog", "taskbar_window_visible")` + markers `["start_taskbar()", "ming-taskbar.ready", "while true; do"]` | 删除整段。改为断言三个 ELF/入口存在：`require_file("usr/local/bin/ming-wm")`、`require_file("usr/local/bin/ming-session")`、`require_file("usr/local/bin/ming-shell")`；再断言 `usr/lib/systemd/user/ming-session.service` 含 `WantedBy=graphical-session.target` |
| 2 | **2868–2881** | `require_absent` 退役列表（`ming-dock` / `ming-dock-watchdog` / `ming-refresh-dock-launchers` / `usr/share/plank` / `home/user/.config/plank` / `etc/skel/.config/plank` / 2 个 autostart / `ming-status-widget-toggle` / `ming-status-center` / 2 个 desktop / `status-widget.json`） | **保留全部**（这些确实必须不存在），并**追加**：`usr/local/bin/ming-taskbar`、`ming-taskbar-watchdog`、`ming-taskbar-toggle`、`ming-picom`、`ming-window-control`、`ming-window-manager-watchdog`、`ming-desktop-healthcheck`、`ming-session-healthcheck`、`ming-phone-desktop`、`ming-phone-desktop-watchdog`、`ming-apply-appearance`、`home/user/.config/picom`、`etc/xdg/picom`、`home/user/.config/xfce4`、`etc/skel/.config/xfce4`、`usr/share/xsessions/xfce.desktop` |
| 3 | **2883** | `require_file("usr/share/themes/Ming-Dark/gtk-3.0/gtk.css", "#151A18")` | 保留（GTK3 兼容仍在），但**追加** GTK4：`require_file("usr/share/themes/Ming-Dark/gtk-4.0/gtk.css", "--ming-color-canvas")` |
| 4 | **2884** | `require_file("usr/share/themes/Ming-Dark/xfce-notify-4.0/gtk.css", "window#XfceNotifyWindow")` | **删除**。Xfce 通知守护不存在了。替换为：`require_file("usr/share/ming-os/tokens/tokens.css", "--ming-color-notification-bg")`（通知背景由令牌提供，契约 §5.2） |
| 5 | **2885** | `require_file("usr/share/themes/Ming-Dark/index.theme", "GtkTheme=Ming-Dark")` | 保留 |
| 6 | **3119–3126** | AppFinder 历史残留检查（6 个 `xfce4/appfinder*` 路径） | **保留**（防升级残留），并**追加**整体目录：`home/user/.config/xfce4/xfconf` 不存在 |
| 7 | **3231–3235** | `ming-apply-appearance` markers `["/desktop-icons/style", "-s 0", "ming-phone-desktop-watchdog"]`；forbidden `["xfce4-panel --quit", "-s 2"]` | **删除**（`ming-apply-appearance` 已废弃）。替换为：`ming-session` 含 `restore_wallpaper` 与 `Shell1.Ready`；forbidden 列表换成 `["xfdesktop", "xfce4-panel", "picom", "plank"]`（新桌面里这些字符串不得出现在任何自研入口中） |
| 8 | **3269–3291** | helper 必存在列表含 `ming-picom`(3277)、`ming-desktop-healthcheck`(3278)、`ming-window-control`(3279)、`ming-window-manager-watchdog`(3288)、`ming-phone-desktop-watchdog`(3283) | 从列表里**删除这 5 项**，换成 `ming-wm` / `ming-session` / `ming-shell` / `ming-greeter` |
| 9 | **3351** | `if "Before=lightdm.service display-manager.service" in storage_unit` | 改成 `Before=greetd.service display-manager.service` |
| 10 | **3382–3397** | `bash_generated_helpers` 含 `ming-window-control`(3386)、`ming-desktop-healthcheck`(3387)、`ming-window-manager-watchdog`(3388) | 删除这 3 项。`validate_generated_executable` 只适用于脚本；新桌面是 ELF，改用 `file` 断言 `ELF 64-bit LSB pie executable` + `nm -D` 断言导出符号 |
| 11 | **3399–3411** | `python_generated_helpers` 含 `ming-phone-desktop`(3407)、`ming-settings`(3408) | 删除 `ming-phone-desktop`；`ming-settings` 保留（新设置中心仍是 Python/GTK4） |
| 12 | **3437–3441** | `require_file("usr/bin/xfce4-display-settings", "Ming OS display settings compatibility launcher")` + markers `["ming-control-center --page display", "xfce4-display-settings.real"]` | **删除**。替换为：`require_file("usr/local/bin/ming-settings", "--page display")`，且 `usr/bin/xfce4-display-settings` 进 `require_absent` |
| 13 | **3446–3450** | `ming-phone-desktop` markers `['self.taskbar_mode = os.environ.get("MING_TASKBAR_MODE", "0") == "1"', "dispatch_activation"]` | **删除**。dock 的行为改由 `desktop/tests/test_shell_singleton.py` + 契约 `T-SUP-*` 覆盖，门禁只断言 `ming-shell` 存在 |
| 14 | **3453** | `ming-window-control` markers 含 `"xfwm4 --replace"` | 整条删除（`ming-window-control` 废弃）；若要保留"能替换已有 WM"的断言，改为 `require_file("usr/local/bin/ming-wm", "--replace")` |
| 15 | **3456–3458** | `require_file("usr/local/bin/ming-desktop-healthcheck", "window_manager")` + `["x11_call()", "x11_id_is_valid()", "timeout --foreground 2s", "json.dumps"]` | **删除** |
| 16 | **3460–3467** | `ming-taskbar-watchdog`（`taskbar_window_visible` + `ming-taskbar.ready`）、`ming-window-manager-watchdog`（`failure_count >= 3` + `["sleep 10", "ming-window-control repair", "window-manager.log"]`）、`autostart/ming-window-manager.desktop` | **删除全部**。替换为 `usr/lib/systemd/user/ming-session.service`（含 `Restart=on-failure`）+ `usr/lib/systemd/user/ming-wm.service` 的 `PartOf=ming-session.service` |
| 17 | **3469–3486** | `ming-picom` markers `["low-memory","safe-graphics-cmdline","software-renderer","virtual-machine-xrender","VirtualBox","QEMU","VMware","no-dri","old-intel-gpu"]` + 3 份 `picom.conf` 的 `inactive-opacity = 1.0` / `active-opacity = 1.0` / `frame-opacity = 1.0` / `unredir-if-possible = false;` | **删除全部**。替换为：`require_file("usr/share/ming-os/settings-defaults.json", "compositor.enabled")`，并断言 `ming-wm` 二进制里有低内存降级字符串（`grep -a` 于 ELF 的 `.rodata`：`software-renderer`、`low-memory`） |
| 18 | **3497–3499** | 必需二进制含 `usr/bin/wmctrl`、`usr/bin/xfce4-screensaver`、`usr/bin/xfce4-screensaver-command` | `wmctrl` 保留（契约 §2.2 明确它是 `_NET_CLIENT_LIST` 的消费方，验收要用）；两个 `xfce4-screensaver*` **删除**，由 `ming-shell` 的 `org.freedesktop.ScreenSaver` 取代（契约 §7） |
| 19 | **3863–3865** | `require_file("etc/lightdm/lightdm.conf.d/60-ming-autologin.conf", "autologin-session=ming-installer")` + markers `["user-session=ming-installer", "greeter-session=lightdm-gtk-greeter", "allow-guest=false"]` | 改成 greetd：`require_file("etc/greetd/config.toml", "command = \"ming-greeter\"")` + markers `["[initial_session]", "[default_session]", "ming-session"]`。注意：**`01_base.sh:4019` 与 `:6403` 也写 lightdm 配置**，这两处不在本方案可改范围，需与 `01_base` 负责人协同 |
| 20 | **3868–3870** | `ming-fix-installed-identity` markers `"autologin-session=xfce"` / `"user-session=xfce"` | 改成 `"autologin-session=ming"` / `"user-session=ming"`（该脚本由 `01_base.sh` 生成，同样需协同） |
| 21 | **3895–3905** | `desktop_runtime` 列表：`usr/sbin/lightdm`、`usr/bin/startxfce4`、`usr/bin/xfce4-session`、`usr/bin/xfce4-panel`、`usr/bin/xfdesktop`、`usr/bin/thunar`、`usr/sbin/mkfs.ext4`、`lib/systemd/system/lightdm.service` | 换成 `usr/sbin/greetd`、`usr/local/bin/ming-session`、`usr/local/bin/ming-wm`、`usr/local/bin/ming-shell`、`usr/local/bin/ming-greeter`、`usr/bin/thunar`（文件管理器仍用 Thunar 过渡）、`usr/sbin/mkfs.ext4`、`lib/systemd/system/greetd.service` |
| 22 | **3906–3908** | `if not (display_manager.exists() ...)` → 报错文案 `"LightDM is installed but display-manager.service is not enabled"` | 逻辑不变，文案改 `greetd`；`display-manager.service` 应指向 `greetd.service` |
| 23 | **3923–3925** | `installer_session = require_file("usr/local/bin/ming-installer-session", "xfwm4 --replace")` + `"wmctrl -x -a calamares.calamares"` | Live 安装器会话可以继续用 `xfwm4`（Live 环境装 xfwm4），但装机系统不装。断言改为 `require_file("usr/local/bin/ming-installer-session", "calamares.calamares")`，不再要求 `xfwm4 --replace` |
| 24 | **3926–3929** | `require_path("usr/bin/xfwm4")`（注释明确说"2026-10-04 VM 起了一个 exec xfwm4 但没装包的 ISO"） | **改为 `require_path("usr/local/bin/ming-wm")`**，并保留原来那条教训的注释（改成"断言 ELF 真实存在，而不是只匹配启动器文本"）。若 Live 仍用 xfwm4，则改成"二选一"：`xfwm4` 或 `ming-wm` 至少存在一个，且装机系统必须有 `ming-wm` |
| 25 | **3930–3939** | Noto 字体三条 + `fc-match` + fontconfig policy markers | **保留全部**（新桌面同样依赖 Noto Sans CJK SC） |

### 5.2 `validate_required_desktop_runtime`（`:2123-2348`）的改动

| 行号 | 现状 | 建议 |
|---|---|---|
| 2127–2130 | 校验 `gi.require_version('Gtk','4.0')` + `Adw` | **保留**（新桌面全靠 GTK4/libadwaita） |
| 2132–2137 | 必需命令 `brightnessctl xdotool wmctrl pactl bluetoothctl upower pkexec lxpolkit notify-send zenity xprop nm-online fc-match Xvfb dbus-daemon` | 保留；**追加** `greetd`（可选，Live 环境可能没有） |
| 2166–2172 | 必需包列表（含 `gir1.2-gtk-4.0`、`gir1.2-adw-1`、`libadwaita-1-0`） | **追加** 编译期包：`meson`、`ninja-build`、`build-essential`、`libxcb1-dev`、`libxcb-util-dev`、`libxcb-icccm4-dev`、`libxcb-keysyms1-dev`、`libxcb-randr0-dev`、`libxcb-xinerama0-dev`、`libxkbcommon-x11-dev`（准确清单见 `desktop-build.md` §2） |
| 2191–2197 | Xorg `modesetting_drv.so` 二选一 | 保留 |

### 5.3 不需要改的

- `:3965-3973` 的 `systemd-analyze verify`（3 个 unit）：只要新 unit 一并加进这个列表即可
- `:3975-3988` 的 **AVX 指令扫描**：它扫 `usr/local/bin` 下所有 ELF，`ming-wm` / `ming-session` / `ming-shell` 落地后**自动被覆盖**，这正是我们要的（2GB 地板机器不能被 AVX 二进制拖死）。**这条门禁不要动**，它是新桌面唯一现成的 CPU 兼容性保险。
- `:3496-3510` 的 `for binary in [...]` + `require_path(binary)`（硬件/固件/内核模块/网络守护）：与桌面无关
- `:3675-3682` 的 `mbpfan` 硬件守卫：与桌面无关

---

## 6. 分阶段迁移顺序

**设计原则**：每一步结束时，`bash -n modules/*.sh`、`python3 -m pytest -q tests/`、
以及 R4 门禁都必须仍能通过。因此**先做"加法"，再做"减法"，最后做"文本割接"**。

### 阶段 0 · 骨架与文档（本次交付）

- 新增 `desktop/**`（骨架，不参与构建）与 `docs/build/*.md`
- **不碰** `modules/`、`build_onion_os.sh`、`tests/`
- 验证：`git status` 只多出 `desktop/` 与 `docs/build/`；`pytest -q` 全绿

### 阶段 1 · 模块插槽（纯加法，零行为变更）

- 新建 `modules/03_graphics.sh` / `04_wm.sh` / `09_shell.sh` / `10_tools.sh`，每个只有：
  ```bash
  #!/usr/bin/env bash
  set -uo pipefail
  main() { echo "=====> [0X_xxx] 占位（阶段 1）<====="; }
  main
  ```
- `build_onion_os.sh:1177-1185` 按 §2.1 更新数组（`03_desktop.sh` **保留在原位**）
- 验证：`build_onion_os.sh --from modules` 能跑完；`pytest -q` 全绿（新模块名不在任何测试断言里）；
  `build_inputs_sha256` 变化导致 checkpoint 失效属预期

> 这一步的价值：先证明"加模块"这件事在 rsync / chmod / hash / run_modules 四个环节都无副作用，
> 后面搬代码时若出问题，可以确定不是模块机制本身。

### 阶段 2 · 编译链落地（`desktop/wm` 真正进镜像）

- `04_wm.sh` 增加：在 chroot 内 `meson setup build-desktop /tmp/ming-build/desktop && ninja`
  → `install -m 0755 build-desktop/wm/ming-wm /usr/local/bin/ming-wm`
- **此时 `ming-wm` 只是探针**（打印 `_NET_SUPPORTED` 后退出），不接管会话
- R4 门禁**新增**（不改旧的）：`require_file("usr/local/bin/ming-wm")` + `file` 断言 ELF
- 验证：构建机产出的 ISO 里 `/usr/local/bin/ming-wm --version` 正常；
  `Xvfb :99 & DISPLAY=:99 ming-wm` 打印 `_NET_SUPPORTED=<n>`
- **关键**：这一步之后，"工具链是否通"这件事就有构建机证据了，不必等到桌面写完

### 阶段 3 · 图形域搬出（`03_graphics.sh`）

- 把 `03_desktop.sh` 的 `1265-2842`（HiDPI / 图标 / Mint 主题 / 主题 / 壁纸，共 1578 行）
  搬到 `03_graphics.sh`，同时**在 `03_desktop.sh` 里删除**
- 用**双跑开关**保护测试：`03_graphics.sh` 的 `main()` 里
  `[[ "${MING_LEGACY_DESKTOP_SECTIONS:-1}" == "1" ]] && exit 0`
  —— 阶段 3 默认 `MING_LEGACY_DESKTOP_SECTIONS=1`，新模块不执行，行为完全不变
- **但测试会因为文本被搬走而变红**（`test_visual_tokens.py` / `test_ming_mint_ui_contracts.py` /
  `test_appearance_2641.py` 等读 `03_desktop.sh` 文本）
- 处理方式：本阶段**只搬 `desktop/design/` 的源文件**（图标 SVG、主题 CSS），
  **不删 `03_desktop.sh` 的 heredoc**；`03_graphics.sh` 负责"从 `desktop/design/` 安装"，
  `03_desktop.sh` 的旧 heredoc 由开关关掉执行。这样文本还在，测试仍绿
- 验证：ISO 里主题/壁纸/图标与旧版**逐字节一致**（`sha256sum` 对比 `usr/share/themes/Ming-Dark/gtk-4.0/gtk.css` 等）

### 阶段 4 · WM/会话域（`04_wm.sh`，风险最高，单独一个阶段）

- 实现 `ming-session`（启动顺序按契约 §3 冻结表）+ 让 `ming-wm` 真正接管
  `SubstructureRedirect`（先只做最小 EWMH：`_NET_SUPPORTING_WM_CHECK` +
  `_NET_SUPPORTED` + `_NET_CLIENT_LIST`，其余 7 条根属性留到阶段 5）
- `04_wm.sh` 写 greetd 配置（`/etc/greetd/config.toml`）+ `ming-greeter`
- **同时保留 `xfwm4` + `lightdm` 作为降级路径**：`ming-session` 起不来时，
  会话落到 `startxfce4`；lightdm 的 `[Seat:*]` 仍存在但 `autologin-session` 指向新会话
- R4 门禁：**新增**新断言，**旧断言一条不删**（两条路都在，都该过）
- 验证：ISO 装机后能进新桌面；把 `ming-wm` 二进制改名，系统必须能退回 Xfce 会话（降级演练）

### 阶段 5 · Shell 域（`09_shell.sh`）

- 实现 `ming-shell`（顶栏 + dock + 桌面 + OSD + 通知，单进程单实例）
- 通知守护从 `ming-notifications` 切到 `ming-shell` 内的 `org.freedesktop.Notifications`
- 此时可以**第一次删代码**：`05_shell` 相关的 12 个废弃入口（§3.3 B 组）从
  `03_desktop.sh` 里删掉，并加进 R4 的 `require_absent`
- 验证：`busctl --user introspect os.ming.Shell /os/ming/Shell` 有 `Ready` 属性；
  `notify-send test` 能弹出且样式来自 tokens.css

### 阶段 6 · 工具域（`10_tools.sh`）+ 安装器域（可选 `11_installer.sh`）

- 五个标准工具落位；`ming-settings` 成为唯一设置入口（`ming-control-center` 进 `require_absent`）
- `8572-10011` 的安装器代码搬出（`11_installer.sh`，用空号）
- 验证：设置中心能改显示/外观并即时生效（tokens.css 重载 ≤200ms）

### 阶段 7 · 文本割接（唯一需要与测试负责人同批的一步）

- 删除 `modules/03_desktop.sh`，或把它变成 3 行的转发壳（`source` 4 个新模块）
- 同批更新 57 处测试引用（`grep -rl 03_desktop tests/`），把读 `03_desktop.sh` 文本的断言
  改为读对应的新模块文件
- 更新 R4 门禁：执行 §5.1 的全部 25 条替换
- 验证：`pytest -q` 全绿 + 一次完整 `--profile release` 构建通过 R4 门禁

### 为什么不能一次切换

| 一次切换会发生什么 | 阶段化的代价 |
|---|---|
| 57 处文本断言同时变红，无法区分"拆分错"还是"实现错" | 每个阶段只让 ≤3 个测试文件受影响，且能立刻定位 |
| R4 门禁 25 条断言同时失效，构建直接失败，没有中间状态可回滚 | 每阶段只改 2–4 条门禁断言 |
| `ming-session` 与 `ming-shell` 同时上，起不来时无法判断是谁的问题 | 阶段 4 保留 Xfce 降级路径，阶段 5 才切 shell |
| 2GB 地板机器上一次换掉全部常驻进程，OOM 无法归因 | 阶段 4/5 各减一半常驻进程，可分别测量内存 |

---

## 7. 三个最大风险

### 风险 1 · 57 处"读文本"的测试让拆分变成**双人跳伞**

53 个测试文件、57 处引用 `modules/03_desktop.sh`，其中绝大多数是
`DESKTOP = (ROOT / "modules" / "03_desktop.sh").read_text()` 然后 `assertIn(marker, DESKTOP)`。
这不是行为测试，是**源码文本快照测试**。只要代码搬走，它们就红——而且红得没有信息量
（"marker 不在文件里"既可能是搬走了，也可能是写错了）。

**缓解**：阶段 3–6 一律用"文本留在原地 + 执行开关关掉"的方式过渡（§6 阶段 3 的双跑开关），
把真正的文本删除集中到阶段 7，与测试负责人同一批提交。
**未缓解的残余风险**：阶段 7 那一次提交是**原子性**的，一旦有遗漏的引用，构建与测试会同时失败，
且必须在同一个 PR 里修完。

### 风险 2 · R4 门禁是"构建成功"的唯一证据，而它现在整段是 Xfce 的

`build_onion_os.sh:2350-3990` 这 1640 行门禁里，**至少 25 处断言的对象在新桌面里不存在**
（§5.1）。它不是"顺手改改"，而是**新桌面的验收标准本身需要重写**：
现在它验的是"xfce-notify 的 CSS 里有 `window#XfceNotifyWindow`"，
新桌面该验的是"`_NET_SUPPORTED` 的原子集合与契约 §2–§5 逐条相等"（`T-SUP-01`）。

**最大的陷阱**：阶段 4 里 `ming-wm` 一旦接管 `SubstructureRedirect`，而门禁还在断言
`usr/bin/xfwm4` 存在且 `ming-window-control` 里有 `xfwm4 --replace`——
**门禁会"通过"，但通过的是旧世界**。必须同时加新断言，而不是替换旧断言
（§6 阶段 4 明确要求"旧断言一条不删"）。

### 风险 3 · 2GB 地板上"三个常驻进程"的预算没人算过

现状常驻进程（会话内）约 9 个：`xfce4-session` + `xfce4-panel` + `xfdesktop` + `xfwm4` +
`picom` + `plank` + `ming-taskbar` + `ming-phone-desktop` + `ming-session-healthcheck`
（外加各自的 watchdog）。新架构是 3 个：`ming-session` + `ming-wm` + `ming-shell`。

听起来是净收益，但：

- `ming-shell` 是**单进程**同时画顶栏 + dock + 桌面 + OSD + 通知。任何一个层的泄漏
  （桌面图标缓存、通知历史、dock 的 `.desktop` 图标 pixbuf）都会拖垮整个 shell，
  而现在这些是分开的进程，崩一个不影响别的。
- `ming-wm` 与合成器同进程，意味着合成器的帧缓冲（1920×1080×4 ≈ 8.3MB/窗口）与
  WM 的数据结构共享地址空间，**没有进程边界可以 OOM-kill 单独回收**。
- `earlyoom` 的 `--avoid` 正则（`01_base.sh:5521`）现在避开了
  `xfce4-session|lightdm|pipewire|...|ming-phone-desktop|ming-update`，
  **没有 `ming-wm` / `ming-session` / `ming-shell`**。这三个被杀掉，用户看到的是黑屏。

**缓解**：阶段 4/5 各引入一次内存测量（`systemd-cgtop` + `ps_mem` 快照），
并把 `ming-session` / `ming-wm` / `ming-shell` 加进 `earlyoom` 的 `--avoid`。
这一条**必须在阶段 4 之前完成**，否则新桌面第一次上机就可能被自己的 OOM 策略打死。

---

## 8. 附：本次分析用到的可复现命令

```bash
# 行数 / 字节数 / 函数数
wc -l modules/03_desktop.sh                                          # 10791
wc -c modules/03_desktop.sh                                          # 422872（≈422 KB）
grep -cE '^[a-zA-Z_][a-zA-Z0-9_]*\(\)' modules/03_desktop.sh        # 215

# heredoc 段数与占用行数（9413 / 10792 = 87.2%）
python3 - <<'EOF'
import re
lines = open('modules/03_desktop.sh', encoding='utf-8', errors='replace').read().split('\n')
in_h, delim, total, n = False, None, 0, 0
for l in lines:
    if not in_h:
        m = re.search(r"<<-?\s*'?\"?([A-Za-z_][A-Za-z0-9_]*)'?\"?\s*$", l)
        if m and '<<' in l:
            in_h, delim, n, total = True, m.group(1), n + 1, total + 1
            continue
    else:
        total += 1
        if l.strip() == delim:
            in_h = False
print(n, total, f"{total/len(lines)*100:.1f}%")
EOF
# → 185 9413 87.2%

# heredoc 落位到 /usr/local/{bin,sbin} 的次数（拆分后必须为 0）
grep -cE 'cat > /usr/local/(bin|sbin)/' modules/03_desktop.sh        # 55（50 个不同目标）

# 入口点对账（88 个命令名 / 90 个路径）
grep -oE '/usr/local/(bin|sbin)/ming-[a-z0-9.-]+' modules/03_desktop.sh | sort -u | wc -l   # 90
grep -oE '/usr/local/(bin|sbin)/ming-[a-z0-9.-]+' modules/03_desktop.sh \
  | sed -E 's#.*/##; s/\.(py|sh)$//' | sort -u | wc -l                                     # 88

# 03_desktop.sh 引用了哪些 build_onion_os.sh 位置
grep -n '03_desktop' build_onion_os.sh                                                     # 1180, 1815, 1820

# 测试耦合面
grep -rl '03_desktop' tests/ | wc -l                                                       # 53
grep -rn '03_desktop' tests/ | wc -l                                                       # 57

# R4 门禁里的 Xfce 家族硬编码
grep -n 'xfce\|Xfce\|picom\|plank\|taskbar\|lightdm' build_onion_os.sh | awk -F: '$1>2349'
```
