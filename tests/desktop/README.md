# Ming OS 桌面回归测试骨架（`tests/desktop/`）

这七个测试对应 Ming OS 26.5.0 Beta「X11 + GTK4 + 自研 WM/合成器 + greetd + 单实例 shell」
重做要解决的七个用户验收 bug。它们现在是**先红后绿**的红方骨架：**默认全部 skip**，
组件实现到位后自动开始真跑。

- 记录来源：`docs/reports/ming-os-26.4.1-rc4-user-acceptance-findings-2026-08-30.md`
- 设计依据：`docs/superpowers/specs/2026-08-25-ming-status-widget-design.md`、
  `docs/superpowers/specs/2026-08-27-ming-store-widget-audit-design.md`、
  `docs/superpowers/plans/2026-08-25-ming-status-widget-and-fullscreen-dock.md`
- 每个测试文件顶部都写了：bug 现象 / 旧根因 / 新架构解法 / 对应契约文档章节

## 为什么现在全部 skip

三个原因，按影响面排序：

1. **新桌面组件还不存在。** bug01 需要自研 WM 在跑（`is_ming_wm()`），bug04 需要
   `ming-session` 启动 broker，bug05/bug06 需要单进程 shell（`ming-shell`）。这些
   二进制还没装，前置条件直接不成立。
2. **测试机没有 X11 会话。** 主套件跑在无 `DISPLAY` 的环境里，`x11_available()`
   为假。桌面断言必须有一个真在跑的 X server 才有意义。
3. **观测工具不在。** 断言要读 `xprop`/`xwininfo`/`xdotool`/`wmctrl`、截图
   （ImageMagick `import` 或 `xwd`）、D-Bus（`busctl`/`gdbus`）、无障碍树（`pyatspi`）。
   缺任何一个，相关断言就 skip 而不是假装通过。

关键约束：**skip 不能变成 error**。`harness.HarnessUnavailable` 是
`unittest.SkipTest` 的子类，所以任何 helper 缺依赖时抛它，测试只会 SKIP 并带上
可读原因。这也是主套件基线能保持 `1702 tests OK (skipped=36)` 的原因。

`tests/desktop/` 目录**故意没有 `__init__.py`**：`python3 -m unittest discover -s tests`
不会递归进没有 `__init__.py` 的子目录，所以这 28 个桌面测试不进主套件门禁。
需要单独跑时显式指目录：

```bash
python3 -m unittest discover -s tests/desktop -p 'test_*.py' -v
```

## 什么条件下会自动开始跑

每个测试模块导出一个 `preconditions()`，返回 `(名字, 判定函数, 说明)` 三元组。
判定函数永不抛异常，只返回 bool。模块级 `@unittest.skipUnless(...)` 用同一组判定
决定是否整模块 skip，`scripts/verify/desktop-bugs.py` 用同一组判定生成 SKIP 理由
——**同一份真相，两处复用**。

| bug | 文件 | 前置条件（全部满足才真跑） |
|---|---|---|
| 01 全屏 | `test_bug01_fullscreen.py` | `DISPLAY` 可用、`is_ming_wm()` 为真、`xwininfo`、`xprop`、`wmctrl` 或 python-xlib、能开一个普通测试窗口 |
| 02 商店 | `test_bug02_store_grid.py` | `DISPLAY` 可用、`ming-store` 存在、AT-SPI 可用、`ming-store --status` 能跑 |
| 03 终端 | `test_bug03_terminal_close.py` | `DISPLAY` 可用、有终端二进制、AT-SPI 或截图工具、`xprop`、`xdotool` |
| 04 夏海小明 | `test_bug04_xiahai_launch.py` | `DISPLAY` 可用、`ming-session`/`ming-launch` 存在、应用或 desktop entry 存在、`xdotool`、`xprop` |
| 05 小组件 | `test_bug05_widget_toggle.py` | `DISPLAY` 可用、shell 存在、AT-SPI 或 `xdotool`、`xwininfo` |
| 06 右键菜单 | `test_bug06_context_menu.py` | `DISPLAY` 可用、shell 存在、`xdotool`、AT-SPI、**`XDG_DESKTOP_DIR` 指向 TMPDIR 内** |
| 07 校时 | `test_bug07_clock_sync.py` | `DISPLAY` 可用、`ming-settings` 存在、`timedatectl show` 能跑、`ming-time-sync` 存在、AT-SPI |

`python3 scripts/verify/desktop-bugs.py --list` 会按当前环境逐条打印哪些满足、
哪些不满足，以及不满足时缺的是什么。

### 两个必须手动准备的前置

- **bug06 的桌面目录隔离。** 测试会真的创建目录，所以拒绝在真实桌面上跑。
  必须先导出 TMPDIR 内的 `XDG_DESKTOP_DIR`：
  ```bash
  export XDG_DESKTOP_DIR=$(mktemp -d)
  ```
  （测试内部还会再用 `harness.isolated_desktop_dir()` 换一个一次性目录并清理。）
- **bug01 的 WM 判定。** 无头环境里 WM 名可能还没发布，可用
  `MING_DESKTOP_WM=ming` 显式覆盖；正常会话里靠
  `_NET_SUPPORTING_WM_CHECK` → `_NET_WM_NAME` 自动判定。

### 无头跑法

```bash
# 起一个 1280x800 的 Xvfb，再在里面跑桌面测试
python3 - <<'PY'
import sys; sys.path.insert(0, "tests/desktop")
import harness, subprocess, os
with harness.start_xvfb(1280, 800) as xvfb:
    print("display:", xvfb.display)
    subprocess.run([sys.executable, "-m", "unittest", "discover",
                    "-s", "tests/desktop", "-p", "test_*.py", "-v"],
                   env=xvfb.env)
PY
```

## 两种模式

`scripts/verify/desktop-bugs.py` 是唯一的运行器。

```bash
# lenient（默认，进主套件门禁）：前置不满足 = SKIP，不算失败
python3 scripts/verify/desktop-bugs.py

# strict（M1+ 里程碑门禁）：前置不满足 = FAIL，任何 FAIL/SKIP 都退出非 0
python3 scripts/verify/desktop-bugs.py --mode=strict

# 只跑一个 bug，并打印未满足的前置明细
python3 scripts/verify/desktop-bugs.py --only bug03 -v

# CI 用机器可读输出
python3 scripts/verify/desktop-bugs.py --mode=strict --json

# 不跑，只看 bug 清单和前置条件
python3 scripts/verify/desktop-bugs.py --list
```

输出是每个 bug 一行 `PASS/FAIL/SKIP` + 计数 + 一行理由；FAIL 时下面附完整断言
文本（含 expected vs actual），不用重跑就能定位。

退出码：

| 码 | 含义 |
|---|---|
| 0 | 全部 PASS（lenient 下：没有 FAIL 即可，SKIP 允许） |
| 1 | 有 FAIL；或 strict 模式下有 SKIP |
| 2 | 用法错误（`--mode` 非法、模块缺失、`--only` 选择器未知） |

strict 模式存在的意义：**防止里程碑把"跳过"当成"完成"**。M1 之后跑 strict，
任何一个 bug 只要前置还没满足就直接红，逼着把组件真正装起来。

## 怎么把 skip 逐个变成真跑

按依赖顺序做，每一步都能独立验证：

1. **先让 X 跑起来。** 装 `Xvfb` + `xprop` + `xwininfo` + `xdotool` + `wmctrl`，
   确认 `harness.x11_available()` 变真。此时 bug01 的 `x11_display`、
   bug03 的 `xdotool` 等前置会翻绿。
2. **装观测工具。** 截图用 ImageMagick（`import`）或 `xwd`+`convert`；无障碍树用
   `python3-pyatspi`（bug02/03/05/06/07 都依赖它）。缺 Pillow 也能跑——harness 自带
   纯 Python 8-bit PNG 解码器，已对 `assets/wallpaper-ming-dark.png` 与 Pillow
   逐像素比对一致。
3. **把新组件装到 PATH 或 `/usr/local/lib/ming-os`。** `harness.ming_component_present()`
   认 `shutil.which`、`COMPONENT_SEARCH_PATHS`、`COMPONENT_ALIASES`，开发树里
   `assets/<name>.py` 也算存在。装一个翻绿一个：`ming-store` → bug02，
   `ming-terminal` → bug03，`ming-session` → bug04，`ming-shell` → bug05/06，
   `ming-time-sync` + `ming-settings` → bug07。
4. **实现自研 WM 并让它发布 `_NET_SUPPORTING_WM_CHECK`/`_NET_WM_NAME`。**
   `harness.is_ming_wm()` 认 `ming-wm` / `ming-compositor` / `ming-desktop` 前缀。
   这是 bug01 唯一剩下的门槛。
5. **导出 `XDG_DESKTOP_DIR`** 到 TMPDIR 内，解锁 bug06 的文件系统断言。
6. **每个 bug 单独跑 strict 确认它真绿了**，再跑整体 strict：
   ```bash
   python3 scripts/verify/desktop-bugs.py --only bug02 --mode=strict -v
   python3 scripts/verify/desktop-bugs.py --mode=strict
   ```
7. **真绿之后不要删 skip 条件。** 它们是环境契约，不是临时脚手架：换到没有 AT-SPI
   的机器上，测试应该回到 SKIP 而不是 FAIL。

## harness 能力与降级行为

`tests/desktop/harness.py` 是唯一接触外部世界的层。每个 helper 的 docstring 都有
`Degrades:` 一行说明缺依赖时怎么办；总表在模块顶部。要点：

### 属性读取：必须按真实类型读

X 属性有类型，**不能用统一的 8 位字符串格式读**。EWMH 里
`_NET_SUPPORTING_WM_CHECK` / `_NET_CLIENT_LIST` 是 WINDOW（32 位），
`_NET_WORKAREA` / `_NET_FRAME_EXTENTS` 是 CARDINAL（32 位）。如果像最初那样写
`xprop -f <prop> 8s <prop>`，xprop 会直接返回：

```
_NET_SUPPORTING_WM_CHECK: Type mismatch: assumed size 8 bits, actual size 32 bits.
```

于是三个 32 位读取点全部读不到值，bug01 恒为 SKIP。**正确做法是不加 `-f`**，让
xprop 按属性真实类型输出，再在 Python 侧按类型解析。因此读取层分成语义化接口：

| 读取器 | 适用属性 | 返回 |
|---|---|---|
| `read_root_property(prop)` | 字符串（`_NET_WM_NAME`） | `str` / `None` |
| `read_root_property_typed(prop)` | 任意 | `(类型名, 原始值串)` / `None` |
| `read_root_window(prop)` | WINDOW（32 位） | `int` / `None` |
| `read_root_window_list(prop)` | WINDOW 列表（32 位） | `[int, ...]` |
| `read_root_cardinals(prop)` | CARDINAL 列表（32 位） | `[int, ...]` |
| `read_window_property(win, prop)` | 窗口字符串（`WM_CLASS`） | `str` / `None` |
| `read_window_cardinals(win, prop)` | 窗口 CARDINAL（`_NET_FRAME_EXTENTS`） | `[int, ...]` |
| `read_window_atoms(win, prop)` | 窗口 ATOM（`_NET_WM_STATE`） | `[str, ...]` |

**新增属性时按类型选读取器**，不要图省事用 `read_root_property`。`Type mismatch`
输出会被解析层识别为「无值」，绝不会被当成属性值——`test_harness_parsers.py`
里有专门守住这条的用例。

| helper | 缺依赖时 |
|---|---|
| `x11_available()` / `is_ming_wm()` / `*_available()` | 返回 `False`，永不抛 |
| `require_x11()` / `require_tool()` | 抛 `HarnessUnavailable`（= SKIP） |
| `start_xvfb()` | 无 `Xvfb` → `HarnessUnavailable`；退出时 terminate→kill 并清 `/tmp/.X<n>-lock` |
| `current_wm_name()` / `read_*_property*()` | `xprop` → python-xlib → xcffib；三者都无 → `HarnessUnavailable`；属性不存在 → `None` |
| `get_window_geometry()` / `list_windows()` | 工具缺失或窗口已消失 → `HarnessUnavailable`（调用方用轮询处理"暂时消失"） |
| `screenshot()` | 无 `import`/`xwd` → `HarnessUnavailable` |
| `pixel_diff()` | 有 Pillow 用 Pillow，否则内置纯 Python PNG 解码器；非 8-bit/JPEG 且无 Pillow → `HarnessUnavailable` |
| `dbus_call()` | 无 `busctl`/`gdbus` 或无总线 → `HarnessUnavailable` |
| `accessible_nodes()` | 无 `pyatspi` 或 AT-SPI 总线不通 → `HarnessUnavailable` |
| `ming_component_present()` | 永远返回 bool，永不抛 |
| `launch()` | 可执行文件不存在 → `HarnessUnavailable`；窗口不出现 → `HarnessTimeout`（`AssertionError` 子类，判 FAIL）；进程始终清理 |

**等待全部是条件轮询**，没有 `sleep` 堆砌：`harness.poll()` 立即求值一次，之后每
20 ms 重查，超时抛 `HarnessTimeout`，消息里带耗时、期望描述、实际观测值和上下文
（如当前窗口列表）。延迟预算（商店 ≤2s、菜单 ≤300ms、夏海 ≤3s）都用
`harness.measure()` 实测，不用被测程序自报的数字。

## 断言强度（只加严，不放松）

| bug | 关键断言 |
|---|---|
| 01 | 窗口 x/y/w/h **严格等于**屏幕几何；`_NET_FRAME_EXTENTS` 四项**全 0**（属性缺失也算失败）；dock 每个窗口都 `HIDDEN`/`BELOW` 或未 mapped；`_NET_WORKAREA` 每个桌面都等于全屏区域；退出全屏后尺寸还原 |
| 02 | 从 map 到可交互 **≤2000ms**（实测）；AT-SPI 卡片几何按行聚类，**某行 ≥3 张**（单列布局必然失败）；搜索非空；安装按钮状态属于四态之一；provider 状态结构化且 `unavailable` 必须带 reason |
| 03 | 存在可见关闭控件（AT-SPI 节点，或 hover 时标题栏重绘）；触发后窗口离开 `_NET_CLIENT_LIST` **且**进程退出；frame extents 为 0 时控件仍在（证明是 CSD 不是 WM 给的） |
| 04 | 经 broker 激活后 **≤3000ms** 出现 mapped 窗口；窗口能拿到焦点且客户区 ≥200×200；未知 app id 必须非 0 退出并给出可读原因 |
| 05 | 10 次折叠/展开，两个状态的 x/y/w/h **零漂移**；widget 窗口数恒为 1（无重复实例）；每状态 AT-SPI 节点数恒定（无重复内容），且展开 > 折叠 |
| 06 | 右键后 **≤300ms** 出现菜单表面；菜单里有「新建文件夹」；激活后桌面目录**恰好**多一个**目录**；目录只读时必须不假装成功、shell 不能崩 |
| 07 | helper 状态属于五态之一且字段结构化（`synchronized` 必须是 bool）；helper 状态与 `timedatectl show`/`systemctl is-active` 语义一致；UI 文本映射回的状态与 snapshot 一致；失败态必须有可读 reason，禁止裸「异常」；显示的同步时间与系统时钟偏差 ≤2 天 |

## 文件

```
tests/desktop/harness.py                      测试脚手架（唯一接触外部世界的层）
tests/desktop/test_bug01_fullscreen.py        bug01 真全屏
tests/desktop/test_bug02_store_grid.py        bug02 商店可用 + 卡片网格
tests/desktop/test_bug03_terminal_close.py    bug03 终端关闭键
tests/desktop/test_bug04_xiahai_launch.py     bug04 夏海小明启动
tests/desktop/test_bug05_widget_toggle.py     bug05 小组件折叠/展开
tests/desktop/test_bug06_context_menu.py      bug06 桌面右键菜单
tests/desktop/test_bug07_clock_sync.py        bug07 校时状态
tests/desktop/test_harness_parsers.py         xprop/xwininfo 解析层单测（不需要 X）
scripts/verify/desktop-bugs.py                双模式运行器
```

## 真机验证状态（gpuhome Xvfb `:99` + ming-wm）

2026-10 在 gpuhome 的真实 Xvfb 上跑过，读取层缺陷修复后：

| bug | 状态 | 说明 |
|---|---|---|
| bug01 | **6/6 PASS** | 全屏几何、frame extents 归零、workarea 未收缩全部实测通过 |
| bug03 | 1 FAIL / 1 SKIP / 1 PASS | 该机只有 `xfce4-terminal`，没有 `ming-terminal`，CSD 关闭键尚未实现 —— **真实产品缺口**，不是脚手架问题 |
| bug02/04/05/06/07 | SKIP | 对应组件（`ming-store`/`ming-session`/`ming-shell`/`pyatspi`）在该机未装 |

注意：该机没有 `python3-pyatspi`，所以依赖无障碍树的断言会走截图/像素回退或 skip。

## 纪律

- 不 commit、不 push、不连构建机（`ming-wsl`）。
- 只写 `tests/desktop/` 和 `scripts/verify/` 下的新文件；不动 `tests/` 根目录已有文件、
  不动 `desktop/`、不动 `docs/`。
- 主套件基线必须保持全绿：
  `python3 -m unittest discover -s tests -p 'test_*.py'` → `1702 tests OK (skipped=36)`。
