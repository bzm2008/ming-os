# `desktop/` — Ming OS 26.5.0 自研桌面环境源码

> 状态：**skeleton**。本目录目前只有骨架：目录结构、构建定义、契约链接、负责人。
> 除了 `wm/src/main.c` 是可编译的最小 xcb 探针，**没有任何实现**。
>
> 契约文档（冻结，**以这四份为准**）：
> - [`docs/design/ming-desktop-ipc-summary.md`](../docs/design/ming-desktop-ipc-summary.md) — 组件边界、启动顺序、降级矩阵
> - [`docs/design/ming-desktop-ewmh-matrix.md`](../docs/design/ming-desktop-ewmh-matrix.md) — EWMH/ICCCM 支持矩阵、`T-SUP-*` 测试断言
> - [`docs/design/ming-desktop-dbus-api.md`](../docs/design/ming-desktop-dbus-api.md) — `os.ming.*` D-Bus 接口
> - [`docs/design/ming-desktop-config-schema.md`](../docs/design/ming-desktop-config-schema.md) — 配置/状态 schema、设计令牌
>
> 构建与验证：[`docs/build/desktop-build.md`](../docs/build/desktop-build.md)
> 旧模块拆分方案：[`docs/build/desktop-module-split.md`](../docs/build/desktop-module-split.md)

---

## 1. 模块地图

| 目录 | 组件 | 语言 | 一句话职责 | 契约 | 负责人 |
|---|---|---|---|---|---|
| `wm/` | **ming-wm** | C11 + xcb | 窗口管理 + 合成，**同一进程**；独占写 root 上所有 `_NET_*` | ewmh-matrix | ming-wm |
| `session/` | **ming-session** | C11 + xcb + GIO | 会话 leader：启动顺序、崩溃重启、降级、锁屏/休眠 | ipc-summary §3/§4、dbus-api §2 | ming-session |
| `shell/` | **ming-shell** | Python + GTK4/PyGObject | 单实例单进程：顶栏 + dock + 桌面图标 + OSD + 通知 | dbus-api §1/§6/§7、config-schema §2/§5 | ming-shell |
| `greeter/` | **ming-greeter** | C11 + GTK4 | greetd 的登录界面（无 X 会话依赖） | ipc-summary §1/§6 | ming-greeter |
| `apps/settings/` | **ming-settings** | Python + GTK4 | 唯一设置中心 | dbus-api §3、config-schema §1 | ming-settings |
| `apps/files/` | **ming-files** | Python + GTK4 | 文件管理器 | dbus-api §3 | ming-files |
| `apps/store/` | **ming-store** | Python + GTK4 | 应用商店 | dbus-api §4 | ming-store |
| `apps/terminal/` | **ming-terminal** | Python + GTK4/VTE | 终端 | config-schema §2 | ming-terminal |
| `apps/launcher/` | **ming-launcher** | Python + GTK4 | Spotlight 式启动器 | dbus-api §1 | ming-launcher |
| `lib/` | **libming-ui** | C11 + GTK4 | 共享库：令牌加载、`.desktop` 解析、统一控件 | config-schema §5 | desktop 平台组 |
| `design/` | 视觉资源 | SVG / CSS / JSON | 令牌、图标、Ming-Dark / Ming-Light 主题 | config-schema §5 | desktop 平台组（视觉） |
| `tests/` | 集成测试 | pytest + cmocka | 新桌面自己的测试（**与仓库根 `tests/` 区分**） | ewmh-matrix §11 | desktop 平台组（测试） |

**语言选择的理由**：契约没有钉死实现语言。`wm` / `session` / `greeter` 用 C11（需要精确控制 X11 与进程模型），
`shell` / 五个标准工具用 Python + PyGObject（目标系统已由 `gir1.2-gtk-4.0` / `gir1.2-adw-1` 提供运行时，
且现有 `assets/ming-*.py` 全是 Python，迁移成本最低）。若后续决定 shell 改 C11，
`shell/meson.build` 换成 C 目标即可，目录结构不变。

---

## 2. 目录树

```
desktop/
├── README.md                    # 本文件
├── meson.build                  # 顶层：当前只 subdir('wm')
├── meson_options.txt            # -Dtests=true 打开 cmocka
├── wm/                          # ming-wm：WM + 合成（同一进程）
│   ├── meson.build
│   ├── include/ming-wm.h        # 公共类型与常量（退出码、atom 名）
│   ├── src/
│   │   ├── main.c               # ★ 唯一参与编译的文件：可编译的最小 xcb 探针
│   │   ├── wm.c                 # 占位：SubstructureRedirect / 窗口列表 / 焦点
│   │   ├── composite.c          # 占位：XComposite + XRender/XShm
│   │   ├── geometry.c           # 占位：workarea / strut / 最大化 / 多屏
│   │   ├── ewmh.c               # 占位：atom 表 / _NET_* 写入
│   │   └── input.c              # 占位：xkb / 快捷键 / 指针
│   └── tests/                   # cmocka 单测（test-ewmh.c）
├── session/                     # ming-session
│   ├── meson.build
│   └── src/main.c               # 占位
├── shell/                       # ming-shell（GTK4，单实例）
│   ├── meson.build
│   ├── ming-shell               # 入口脚本
│   └── ming_shell/
│       ├── __init__.py
│       ├── app.py               # Gtk.Application / 生命周期 / D-Bus 注册
│       ├── panel.py             # 顶栏
│       ├── dock.py              # dock
│       ├── desktop.py           # 桌面层（壁纸/图标/右键）
│       ├── osd.py               # OSD 浮层
│       └── notifications.py     # org.freedesktop.Notifications
├── greeter/                     # greetd + GTK4 登录界面
│   ├── meson.build
│   └── src/main.c               # 占位
├── apps/                        # 五个标准工具
│   ├── meson.build
│   ├── settings/{meson.build,main.py}
│   ├── files/{meson.build,main.py}
│   ├── store/{meson.build,main.py}
│   ├── terminal/{meson.build,main.py}
│   └── launcher/{meson.build,main.py}
├── lib/                         # GTK4 共享库（替代 assets/ming-shell-common.py）
│   ├── meson.build
│   ├── ming-ui-tokens.c         # 占位
│   └── ming-desktop-entry.c     # 占位
├── design/                      # 设计令牌 / 图标 / 主题
│   ├── tokens/tokens.md
│   ├── icons/icons.md
│   └── themes/
│       ├── README.md
│       ├── Ming-Dark/gtk.css    # 占位
│       └── Ming-Light/gtk.css   # 占位
└── tests/                       # desktop 自己的集成测试（≠ 仓库根 tests/）
    ├── README.md
    ├── conftest.py              # Xvfb fixture
    └── test_wm_probe.py         # 探针退出码契约
```

---

## 3. 构建方式

**完整说明见 [`docs/build/desktop-build.md`](../docs/build/desktop-build.md)。** 这里只放最短路径。

### 3.1 构建机（Debian 13 trixie，唯一能产出二进制的地方）

```bash
cd /tmp/ming-build/desktop
meson setup /tmp/ming-desktop-build . --prefix=/usr/local -Dtests=true
ninja -C /tmp/ming-desktop-build
```

产物：`/tmp/ming-desktop-build/wm/ming-wm` → 安装到 `/usr/local/bin/ming-wm`。

### 3.2 本机（macOS，只能做快速反馈）

```bash
# C 语法（需要 libxcb 头文件垫片，见 desktop-build.md §1.3）
clang -std=c11 -Wall -Wextra -Wpedantic -Werror \
      -I/tmp/xcbroot -Idesktop/wm/include -fsyntax-only desktop/wm/src/main.c

# Python 语法
python3 -m py_compile desktop/shell/ming_shell/*.py desktop/apps/*/main.py
```

**不要在 macOS 上跑 Debian 构建脚本**，也不要试图用 Homebrew 打通 macOS 链接——
产出的 Mach-O 在 Debian 上无用。

---

## 4. 契约速查

| 我想改… | 该看哪份契约 | 该动哪个目录 |
|---|---|---|
| 窗口行为（焦点、叠放、工作区、全屏） | ewmh-matrix §2–§8 | `wm/` |
| root 上的 `_NET_*` 属性 | ewmh-matrix §2（**只有 `ming-wm` 能写**） | `wm/ewmh.c` |
| 桌面长什么样（顶栏、dock、OSD、通知） | config-schema §2 + §5 | `shell/` |
| 颜色、间距、字号 | config-schema §5（令牌是唯一来源） | `design/tokens/` |
| 启动顺序 / 谁先谁后 | ipc-summary §3（**冻结，不可交换**） | `session/` |
| D-Bus 接口签名 | dbus-api | 各组件 |
| 崩溃了怎么降级 | ipc-summary §4 | `session/` |
| 设置项的键名与类型 | config-schema §1 | `apps/settings/` + `lib/` |

**四条不可违反的边界**（来自 ipc-summary §8）：

1. 改窗口行为 → 改 `ming-wm`；改外观 → 改 `ming-shell` + 令牌。两者不交叉。
2. root 上的 `_NET_*` 只有 `ming-wm` 能写。
3. 配置只有 `ming-settings` 能写，其他人只读。
4. 关机/重启/注销/挂起只有 `ming-session` 能执行。

---

## 5. 现状与下一步

| 项 | 状态 |
|---|---|
| `wm/src/main.c` 可编译的最小 xcb 探针 | ✅ 完成（本机语法 + 编译 + 逻辑路径全部验证过） |
| `wm` 的 meson 构建定义 | ✅ 完成（`meson setup` 在本机解析通过） |
| `wm.c` / `composite.c` / `geometry.c` / `ewmh.c` / `input.c` | ⬜ 只有职责注释，**不参与编译** |
| `session` / `greeter` | ⬜ 只有可编译的 `main()` 骨架 |
| `shell` / 五个标准工具 | ⬜ 只有 `raise SystemExit(...)` 的骨架 |
| `lib` / `design` | ⬜ 只有占位与迁移规则 |
| 真正的 EWMH 实现 | ⬜ 见 `docs/build/desktop-module-split.md` §6 阶段 4 |

**下一步（按 `desktop-module-split.md` §6 的顺序）**：

1. 阶段 2：把 `desktop/wm` 接进 `04_wm.sh`，让构建机能编出 `ming-wm` 探针（**先证明工具链**）
2. 阶段 3：`design/` 的图标与主题从 `03_desktop.sh` 的 heredoc 搬出来
3. 阶段 4：实现 `ming-wm` 的最小 EWMH（`_NET_SUPPORTING_WM_CHECK` + `_NET_SUPPORTED` + `_NET_CLIENT_LIST`）+ `ming-session` 启动顺序
4. 阶段 5：实现 `ming-shell`，切通知守护
5. 阶段 6/7：五个标准工具 + 文本割接（**必须与测试负责人同批**）

---

## 6. 与仓库其他目录的关系

| 目录 | 关系 |
|---|---|
| `modules/` | 构建期落位模块。`desktop/` 的产物由 `03_graphics` / `04_wm` / `09_shell` / `10_tools` 安装。**`desktop/` 不修改 `modules/` 下任何现有脚本** |
| `assets/` | 现有的 Python 工具与图标源。迁移期两者并存：`assets/ming-*.py` 是旧实现，`desktop/` 是新实现 |
| `docs/design/` | **契约文档（另一位同事的路径，本目录只读引用）** |
| `docs/build/` | 构建与拆分文档（本目录的文档放这里） |
| `tests/`（仓库根） | 现有 110 个 pytest 文件，针对 `modules/*.sh` 与 `assets/*.py`。**第三位同事的路径，不要动** |
| `desktop/tests/` | 新桌面自己的测试，与仓库根 `tests/` 严格区分（见 `desktop/tests/README.md`） |
