# `desktop/` 构建与验证（Ming OS 26.5.0 · 新桌面）

> 面向：需要编 `desktop/wm`、或需要判断"这一步能不能在本机做"的工程师。
> 配套文档：[`desktop-module-split.md`](desktop-module-split.md)（模块拆分）、
> [`../../desktop/README.md`](../../desktop/README.md)（源码导航）。

---

## 0. 一句话结论

**macOS 本机可以：语法检查、meson 配置解析、纯逻辑单测（不碰 X）。
macOS 本机不能：跑 Debian 构建、链接 libxcb、执行 `modules/*.sh`。
真正的编译与镜像验证只在 Debian 13 (trixie) 构建机上做。**

本仓库的构建机是 `ming-wsl`（Debian 13 trixie，x86_64）。**本文档不要求也不授权唤醒它**；
需要构建机时由有权限的人执行，命令见 §4。

---

## 1. 本机（macOS）能做什么 / 不能做什么

### 1.1 能做的（本次骨架已经实际跑过）

| 动作 | 命令 | 实际结果（本机 macOS 27.0 / arm64 / Apple clang 16） |
|---|---|---|
| C 语法 + 警告即错误检查 | `clang -std=c11 -Wall -Wextra -Wpedantic -Werror -fsyntax-only <file>` | ✅ 全部 `.c` 通过（`-Wempty-translation-unit` 已处理，见 §1.4） |
| 用真 `libxcb` 头文件编译 | 见 §1.3 的"头文件垫片" | ✅ `desktop/wm/src/main.c` 编译出 `.o` 成功 |
| 链接 | ❌ 本机无 libxcb 动态库 | 用桩函数替代后链接成功，仅验证调用点签名正确 |
| meson 配置解析 | `meson setup build desktop` | ✅ 配置通过（`Project name: ming-desktop`，识别到 `xcb 1.15`） |
| meson 编译单个目标 | `ninja -C build wm/ming-wm` | ✅ 编译步骤成功；❌ 链接步骤失败（`ld: library 'xcb' not found`，预期） |
| Python 语法 | `python3 -m py_compile <files>` | ✅ 全部通过 |
| cmocka 用例逻辑 | 用本地垫片跑 | ✅ `2 test(s), 0 failure(s)` |

### 1.2 不能做的

| 动作 | 为什么不行 |
|---|---|
| `./build_onion_os.sh` 任何形式 | 需要 Debian 13 + root + debootstrap；macOS 上必然失败 |
| `bash modules/03_desktop.sh` | 大量 `apt` / `chroot` / `dpkg` / `/proc` / `systemctl` 调用 |
| 链接出可运行的 `ming-wm` | 没有 libxcb 动态库（`libxcb.dylib`）；X11 也不在系统里 |
| 跑 `Xvfb` + 真 X server 测试 | 没有 X server |
| `pytest -q tests/` | 仓库根的测试套件依赖 `modules/*.sh` 文本与部分 Linux 行为；**本机未安装 pytest**（`python3 -m pytest` → `No module named pytest`） |

> ⚠️ 不要尝试用 Homebrew 装 `libxcb` 来"打通 macOS 编译"——即使装上，
> 产出的 Mach-O 二进制在 Debian 上也用不了，且会让人误以为"本机能出构建物"。
> 本机的定位只是**快速反馈**（秒级语法/配置检查），不是构建。

### 1.3 本机快速反馈的正确姿势

```bash
cd /Users/mac/ming-os

# 1) C 语法（零依赖）
clang -std=c11 -Wall -Wextra -Wpedantic -Werror -fsyntax-only desktop/wm/src/main.c \
      -Idesktop/wm/include 2>&1 | head
# 注意：main.c include 了 <xcb/xcb.h>，没有头文件时会直接报 not found。
# 想要"连头文件一起检查"，用下面的垫片。

# 2) 取一份真实的 libxcb 头文件当垫片（只读、不进仓库）
mkdir -p /tmp/xcbroot && cd /tmp/xcbroot
curl -sS -O "http://deb.debian.org/debian/pool/main/libx/libxcb/libxcb1-dev_1.15-1_amd64.deb"
ar x libxcb1-dev_1.15-1_amd64.deb && tar xf data.tar.xz
mkdir -p xcb && cp usr/include/xcb/*.h xcb/
cd /Users/mac/ming-os
clang -std=c11 -Wall -Wextra -Wpedantic -Werror -I/tmp/xcbroot -Idesktop/wm/include \
      -fsyntax-only desktop/wm/src/main.c && echo SYNTAX_OK

# 3) Python 语法
python3 -m py_compile desktop/shell/ming_shell/*.py desktop/apps/*/main.py desktop/tests/*.py
find desktop -name __pycache__ -type d -exec rm -rf {} +
```

### 1.4 一个本机会踩的坑：`-Wempty-translation-unit`

`desktop/wm/src/wm.c` 等 5 个占位文件 + `desktop/lib/*.c` 目前**只有注释、没有符号**。
`clang -Wpedantic -Werror` 会把空翻译单元判为错误。骨架里已经用一行
`typedef int <name>_skeleton_anchor;` 兜住，**实现落地时删掉那一行**。
（GCC 不报这个错，所以构建机上不会暴露——这是只在 macOS 上才会遇到的差异。）

---

## 2. 构建机（Debian 13 trixie）上编译 `desktop/wm`

### 2.1 依赖包（Debian 包名已逐个核对存在于 trixie）

**构建工具（必需）**

| 包 | 用途 |
|---|---|
| `meson` | 构建系统（trixie 提供 1.7.0，满足 `meson_version: '>= 1.1.0'`） |
| `ninja-build` | meson 后端 |
| `build-essential` | `gcc` / `make` / `libc6-dev` |
| `pkg-config` | `dependency('xcb')` 解析 |

**xcb 核心（当前 `main.c` 只需第一个，其余是后续 WM/合成器必需）**

| 包 | 用途 | 现在需要 |
|---|---|---|
| `libxcb1-dev` | `<xcb/xcb.h>` + `<xcb/xproto.h>` + `libxcb.so` | ✅ 必需 |
| `libxcb-util-dev` | `xcb_aux_*` 辅助（屏幕查找、错误处理） | 阶段 4 |
| `libxcb-icccm4-dev` | ICCCM 的 `WM_NORMAL_HINTS` / `WM_HINTS` 辅助 | 阶段 4 |
| `libxcb-keysyms1-dev` | 键盘 sym 换算 | 阶段 4 |
| `libxcb-randr0-dev` | 多显示器拓扑 | 阶段 4 |
| `libxcb-xinerama0-dev` | 旧式屏幕布局兼容 | 阶段 4 |
| `libxcb-shape0-dev` | 圆角/异形窗口 | 阶段 5 |
| `libxcb-render-util0-dev` | 合成器的图片格式 | 阶段 5 |
| `libxcb-composite0-dev` | 窗口离屏重定向 | 阶段 5 |
| `libxcb-damage0-dev` | 增量重绘 | 阶段 5 |
| `libxcb-xfixes0-dev` | 光标/屏障 | 阶段 5 |
| `libxcb-present-dev` | 帧同步（低延迟） | 阶段 5 |
| `libxcb-sync-dev` | 帧计时 | 阶段 5 |
| `libxcb-shm0-dev` | 共享内存图像（2GB 地板关键） | 阶段 5 |
| `libxcb-dri3-dev` / `libxcb-glx0-dev` | GLX/DRI3 后端 | 阶段 5 |
| `libxcb-xkb-dev` + `libxkbcommon-x11-dev` | 键盘布局 | 阶段 4 |
| `libxcb-cursor-dev` | 光标主题 | 阶段 4 |
| `libxcb-xrm-dev` | Xresource 解析 | 可选 |
| `libxcb-image0-dev` | 图像辅助 | 可选 |
| `libxcb-ewmh-dev` / `xcb-util-wm-dev` | EWMH 辅助（**注意**：我们自己的 `ewmh.c` 要**自己写**，这两个只用来交叉验证语义，不进链接） | 可选 |
| `libx11-xcb-dev` | 需要和 Xlib 混用（第三方库）时 | 可选 |

**测试（可选，`-Dtests=true` 时才需要）**

| 包 | 用途 |
|---|---|
| `libcmocka-dev` | C 单测框架 |
| `xvfb` | 无头 X server（`:99`） |
| `x11-utils` | `xprop` / `xdpyinfo`（EWMH 断言要用） |

**后续组件（阶段 5 起）**

| 包 | 用途 |
|---|---|
| `libgtk-4-dev` | GTK4 开发头（shell/apps/greeter 若用 C） |
| `libadwaita-1-dev` | libadwaita 开发头 |
| `libglib2.0-dev` | GIO/GLib |
| `gir1.2-gtk-4.0` / `gir1.2-adw-1` / `python3-gi` | PyGObject 路线（当前 shell/apps 骨架用的是这条） |
| `libvte-2.91-gtk4-0` + `gir1.2-vte-3.91` | 终端（`ming-terminal`） |
| `greetd` | 登录管理器（替代 lightdm） |

### 2.2 一条命令装齐（构建机 chroot 内）

```bash
apt-get update
apt-get install -y --no-install-recommends \
  meson ninja-build build-essential pkg-config \
  libxcb1-dev libxcb-util-dev libxcb-icccm4-dev libxcb-keysyms1-dev \
  libxcb-randr0-dev libxcb-xinerama0-dev libxcb-shape0-dev \
  libxcb-render-util0-dev libxcb-composite0-dev libxcb-damage0-dev \
  libxcb-xfixes0-dev libxcb-present-dev libxcb-sync-dev libxcb-shm0-dev \
  libxcb-dri3-dev libxcb-glx0-dev libxcb-xkb-dev libxkbcommon-x11-dev \
  libxcb-cursor-dev libxcb-xrm-dev libxcb-image0-dev libx11-xcb-dev
# 测试（可选）
apt-get install -y --no-install-recommends libcmocka-dev xvfb x11-utils
```

> 全部包名已在 `https://packages.debian.org/trixie/<pkg>` 逐个核对存在。
> **不要**把 `libxcb-ewmh-dev` 加进链接——`_NET_*` 的语义由契约
> `docs/design/ming-desktop-ewmh-matrix.md` 定义，不跟随库的默认值。

### 2.3 编译

```bash
# 在 chroot 里，源码已由 run_modules 的 rsync 放到 /tmp/ming-build/
cd /tmp/ming-build/desktop

meson setup /tmp/ming-desktop-build . \
      --prefix=/usr/local \
      --buildtype=debugoptimized \
      -Dtests=true
ninja -C /tmp/ming-desktop-build
ninja -C /tmp/ming-desktop-build test    # 仅当 -Dtests=true
```

产物：

```
/tmp/ming-desktop-build/wm/ming-wm
/tmp/ming-desktop-build/wm/test-ewmh      （-Dtests=true 时）
```

### 2.4 交叉编译 / 架构注意

构建机是 **x86_64**，产物必须是 `ELF 64-bit LSB pie executable, x86-64`。
R4 门禁会扫描 `usr/local/bin` 下所有 ELF 的 **AVX/AVX2 指令**
（`build_onion_os.sh:3974-3988`，检查 `vzeroupper|vinsert|vextract|vbroadcast|vperm|ymm|zmm|avx2`）。
`ming-wm` 一旦落进 `/usr/local/bin` 就自动被这条门禁覆盖，所以：

- **不要**给 meson 加 `-march=native` 或 `-mavx2`
- 默认 `buildtype=debugoptimized` + 不指定 `-march` 是安全的
- 本地验证：`objdump -d wm/ming-wm | grep -Eiq 'ymm|zmm|vzeroupper' && echo FAIL`

---

## 3. `desktop/` 产物如何落到镜像

### 3.1 路径映射（`03_graphics` / `04_wm` / `09_shell` / `10_tools` 统一遵守）

| 源码 | 构建产物 | 镜像内路径 | 归属模块 |
|---|---|---|---|
| `desktop/wm/src/*.c` | `build/wm/ming-wm` | `/usr/local/bin/ming-wm` | `04_wm` |
| `desktop/session/src/*.c` | `build/session/ming-session` | `/usr/local/bin/ming-session` | `04_wm` |
| `desktop/greeter/src/*.c` | `build/greeter/ming-greeter` | `/usr/local/libexec/ming-greeter` | `04_wm` |
| `desktop/shell/ming-shell` + `ming_shell/` | —（Python，无编译） | `/usr/local/bin/ming-shell` + `/usr/local/lib/ming-os/ming_shell/` | `09_shell` |
| `desktop/apps/*/main.py` | — | `/usr/local/lib/ming-os/ming-<tool>/` + `/usr/local/bin/ming-<tool>` | `10_tools` |
| `desktop/lib/*.c` | `build/lib/libming-ui.so` | `/usr/local/lib/ming-os/libming-ui.so.0` | `03_graphics`（共享库随基础层） |
| `desktop/design/themes/Ming-*/` | — | `/usr/share/themes/Ming-*/` | `03_graphics` |
| `desktop/design/icons/` | — | `/usr/share/icons/hicolor/{32x32,48x48,128x128}/apps/` | `03_graphics` |
| `desktop/design/tokens/` | `ming-tokens-gen` 产出 | `/usr/share/ming-os/tokens/tokens.css` + 运行期 `~/.cache/ming/` | `03_graphics` |
| `desktop/tests/` | — | **不进镜像** | — |

### 3.2 systemd / greetd 落位

| 文件 | 镜像内路径 | 归属 |
|---|---|---|
| `ming-session.service`（user unit） | `/usr/lib/systemd/user/ming-session.service` | `04_wm` |
| `ming-wm.service`（user unit，`PartOf=ming-session.service`） | `/usr/lib/systemd/user/ming-wm.service` | `04_wm` |
| greetd 配置 | `/etc/greetd/config.toml`（`command = "ming-greeter"`） | `04_wm` |
| `display-manager.service` 符号链接 | `/etc/systemd/system/display-manager.service` → `/lib/systemd/system/greetd.service` | `04_wm` |
| 旧 Xfce 会话（降级路径，阶段 4 保留） | `/usr/share/xsessions/xfce.desktop` | `02_apps`（不动） |

### 3.3 构建期不做什么

- **不在构建期 `strip`**：`ming-wm` 的符号对 `ming-session` 的就绪探测（`_NET_SUPPORTING_WM_CHECK`）没影响，
  但 `gdb`/`coredump` 需要符号；体积差异对 2GB 机器可忽略。若要 strip，用 `-Db_ndebug=true` 而非 `strip`。
- **不在构建期跑 `ming-wm`**：构建期没有 X server，跑了也只会 `exit 2`。
  真正的运行验证在 §4.4 的 Xvfb 里做。

---

## 4. 一次性验证命令清单

> 按顺序执行。每一步都有**明确的期望输出**；不匹配就停，不要往下走。

### 4.1 本机（macOS）：骨架完整性

```bash
cd /Users/mac/ming-os

# 目录树
find desktop -type f | sort
# 期望：48 个文件（见 desktop/README.md §2 的目录树）

# 没有空目录（git 不跟踪空目录）
find desktop -type d -empty
# 期望：无输出

# 每个 .py / .c 顶部三行契约
grep -rL '职责：' desktop --include='*.py' --include='*.c'
# 期望：无输出（所有 .py/.c 都有"职责："行）
grep -rL '状态：skeleton' desktop --include='*.py' --include='*.c'
# 期望：无输出

# Python 语法
python3 -m py_compile desktop/shell/ming_shell/*.py desktop/apps/*/main.py desktop/tests/*.py
find desktop -name __pycache__ -type d -exec rm -rf {} +
# 期望：无输出，退出码 0
```

### 4.2 本机（macOS）：C 语法（含真 libxcb 头文件）

```bash
# 头文件垫片（一次性，见 §1.3）
[ -d /tmp/xcbroot/xcb ] || { echo "先按 §1.3 准备 /tmp/xcbroot"; exit 1; }

for f in desktop/wm/src/*.c desktop/session/src/main.c desktop/greeter/src/main.c desktop/lib/*.c; do
  clang -std=c11 -Wall -Wextra -Wpedantic -Werror -I/tmp/xcbroot -Idesktop/wm/include \
        -fsyntax-only "$f" || { echo "FAIL $f"; exit 1; }
done
echo "ALL_C_SYNTAX_OK"
# 期望：ALL_C_SYNTAX_OK
```

### 4.3 本机（macOS）：meson 配置解析（不链接）

```bash
# 需要 meson + ninja。macOS 没有系统包时：
python3 -m pip install --target /tmp/mesonpkg meson ninja
# pkg-config 垫片（macOS 无 pkg-config 时）
cat > /tmp/pcshim/pkg-config <<'EOF'
#!/bin/sh
case "$*" in
  *--modversion*xcb*) echo "1.15" ;;
  *--cflags*) echo "-I/tmp/xcbroot" ;;
  *--libs*) echo "-lxcb" ;;
  *--version*) echo "1.8.1" ;;
esac
exit 0
EOF
chmod +x /tmp/pcshim/pkg-config

PYTHONPATH=/tmp/mesonpkg PATH=/tmp/pcshim:$PATH CC=clang \
  python3 -m mesonbuild.mesonmain setup /tmp/mbuild desktop
# 期望：结尾出现
#   Build targets in project: 1
#   ming-desktop 26.5.0
# 注意：随后的 ninja 会在"链接"步骤失败（ld: library 'xcb' not found），
#       这是预期行为，不代表 meson.build 有错。
```

### 4.4 构建机（Debian 13）：编译 + 探针 + 单测

```bash
# 1) 编译
cd /tmp/ming-build/desktop
meson setup /tmp/ming-desktop-build . --prefix=/usr/local -Dtests=true
ninja -C /tmp/ming-desktop-build
# 期望：Linking target wm/ming-wm 成功，无警告（werror=true）

# 2) 产物架构
file /tmp/ming-desktop-build/wm/ming-wm
# 期望：ELF 64-bit LSB pie executable, x86-64

# 3) AVX 扫描（与 R4 门禁同一判据）
objdump -d /tmp/ming-desktop-build/wm/ming-wm \
  | grep -Eiq '\b(vzeroupper|vinsert|vextract|vbroadcast|vperm|ymm[0-9]|zmm[0-9]|avx2)\b' \
  && echo "FAIL: AVX detected" || echo "AVX_CLEAN"

# 4) 无显示时的退出码
DISPLAY= /tmp/ming-desktop-build/wm/ming-wm --display :65535; echo "exit=$?"
# 期望：exit=2

# 5) 版本
/tmp/ming-desktop-build/wm/ming-wm --version
# 期望：ming-wm 0.1.0-skeleton

# 6) 真 X server 下的探针（Xvfb）
Xvfb :99 -screen 0 1920x1080x24 -nolisten tcp &
sleep 1
DISPLAY=:99 /tmp/ming-desktop-build/wm/ming-wm; echo "exit=$?"
# 期望：exit=4（Xvfb 刚起、没有 EWMH 客户端 → _NET_SUPPORTED atom 不存在）
#       输出：ming-wm: screen=1920x1080 root=0x... _NET_SUPPORTED=<absent> supported=0

# 7) 有 WM 时的探针（装了 xfwm4 的构建机上才有意义）
DISPLAY=:99 xfwm4 --daemon &
sleep 1
DISPLAY=:99 /tmp/ming-desktop-build/wm/ming-wm; echo "exit=$?"
# 期望：exit=0，输出 _NET_SUPPORTED=<非零数字>

# 8) cmocka 单测
DISPLAY=:99 ninja -C /tmp/ming-desktop-build test
# 期望：1/1 ewmh OK

kill %1 2>/dev/null
```

### 4.5 构建机：装进镜像后的验证

```bash
# 在 chroot 内（04_wm.sh 执行之后）
test -x /usr/local/bin/ming-wm && echo "wm_installed"
test -x /usr/local/bin/ming-session && echo "session_installed"
file /usr/local/bin/ming-wm | grep -q 'ELF 64-bit LSB pie executable, x86-64' && echo "elf_ok"

# greetd 接管 display-manager
readlink -f /etc/systemd/system/display-manager.service
# 期望：/lib/systemd/system/greetd.service

grep -F 'command = "ming-greeter"' /etc/greetd/config.toml && echo "greeter_ok"

# 旧的 Xfce 桌面栈必须不在（阶段 7 之后）
for p in /usr/bin/xfwm4 /usr/bin/xfdesktop /usr/bin/picom /usr/bin/plank \
         /usr/local/bin/ming-taskbar /usr/local/bin/ming-picom \
         /usr/local/bin/ming-session-healthcheck; do
  [ -e "$p" ] && echo "STILL PRESENT: $p"
done
# 期望：无输出（阶段 7 之后）
```

### 4.6 仓库根回归（每一步拆分后都要跑）

```bash
cd /Users/mac/ming-os

# shell 语法
for f in modules/*.sh build_onion_os.sh; do bash -n "$f" || echo "SYNTAX FAIL $f"; done

# 现有测试套件（110 个文件）
python3 -m pytest -q
# 期望：全绿。任何红都说明拆分破坏了既有契约，不要继续往下拆。
```

### 4.7 一次性总检脚本

```bash
#!/usr/bin/env bash
# 放在构建机上跑：desktop/ 的"能不能编 + 编出来对不对"
set -euo pipefail
SRC="${1:-/tmp/ming-build/desktop}"
BUILD="${2:-/tmp/ming-desktop-build}"
rm -rf "$BUILD"
meson setup "$BUILD" "$SRC" --prefix=/usr/local -Dtests=true
ninja -C "$BUILD"
file "$BUILD/wm/ming-wm" | grep -q 'ELF 64-bit LSB pie executable, x86-64'
objdump -d "$BUILD/wm/ming-wm" | grep -Eiq 'ymm|zmm|vzeroupper' && { echo "AVX FAIL"; exit 1; }
DISPLAY= "$BUILD/wm/ming-wm" --display :65535 && { echo "EXIT-CODE FAIL"; exit 1; } || [ $? -eq 2 ]
Xvfb :99 -screen 0 1920x1080x24 -nolisten tcp & XVFB=$!
sleep 1
DISPLAY=:99 "$BUILD/wm/ming-wm" || [ $? -eq 4 ]
DISPLAY=:99 ninja -C "$BUILD" test
kill $XVFB
echo "DESKTOP_WM_SMOKE_OK"
```

---

## 5. 已知限制

| 限制 | 影响 | 处理 |
|---|---|---|
| macOS 无 `pkg-config` / `meson` / `ninja` | 本机只能靠 pip 装到 `/tmp` | 已在 §1.3 / §4.3 给出垫片命令；**不要把垫片提交进仓库** |
| `desktop/` 目前只有 `wm` 进构建 | `session` / `shell` / `greeter` / `apps` / `lib` 的 `meson.build` 写了但没 `subdir` | 见 `desktop/meson.build` 的注释，按阶段放开 |
| `-Dtests=true` 需要 `libcmocka-dev` | 构建机若没装，`meson setup` 会失败 | 默认 `-Dtests=false`，只在验证时打开 |
| 骨架阶段的 `ming-wm` 不接管 `SubstructureRedirect` | 它只是探针，跑起来不会"管窗口" | 这是刻意的：先证明工具链，再写 WM |
| Live 安装器会话仍需要 `xfwm4` | 阶段 4 之前 `ming-wm` 还不能跑 Live | `ming-installer-session` 的 `xfwm4 --replace` 在阶段 4 之后才改；装机系统不装 `xfwm4` |

---

## 6. 相关文档

| 文档 | 内容 |
|---|---|
| [`desktop-module-split.md`](desktop-module-split.md) | `03_desktop.sh` 拆成 4 个模块的方案、88 个入口点处置、R4 门禁替换清单、分阶段顺序 |
| [`../../desktop/README.md`](../../desktop/README.md) | `desktop/` 模块地图、契约链接、各组件负责人 |
| `../../docs/design/ming-desktop-ipc-summary.md` | 组件边界、启动顺序（冻结）、降级矩阵 |
| `../../docs/design/ming-desktop-ewmh-matrix.md` | EWMH/ICCCM 支持矩阵、`T-SUP-*` 测试断言 |
| `../../docs/design/ming-desktop-dbus-api.md` | `os.ming.*` D-Bus 接口规格 |
| `../../docs/design/ming-desktop-config-schema.md` | 配置/状态 schema、设计令牌 |
