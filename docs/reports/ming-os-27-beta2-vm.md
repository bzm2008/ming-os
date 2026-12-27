# Ming OS 27.0.0 Beta 2 虚拟机验收

## 对应的测试镜像

| 项目 | 核验值 |
| --- | --- |
| 版本 | 27.0.0 Beta 2 · Debian 13 · amd64 |
| 源码快照 | [12e35b9c888fc156fdadee61848f85d665b7aa7b](https://github.com/bzm2008/ming-os/tree/12e35b9c888fc156fdadee61848f85d665b7aa7b) |
| 构建 | [52026451619](https://github.com/bzm2008/ming-os/actions/runs/52026451619) · <code>2700-beta2-12e35b9c888f-20261226T234712Z</code> |
| 文件 | ming-os-27.0.0-beta.2-amd64.iso · 1,677,479,936 字节 |
| ISO SHA-256 | <code>81764c8d0c833094b3a9463ceaaf766c14fa3e61ba07854685420859b76355b8</code> |
| 交付范围 | vm-test · release_eligible=false，未经发行签名，未向线上 OTA 或公开下载渠道推送 |

验收包保留 46 条工作流记录，其中 25 条逐一核对了上述构建号、源码提交及镜像摘要。其余分别属于同源组件及历史对照。验收用分支随后仅记录测试参数、测试修订和本文。请以表内源码与镜像身份为准。

## 四套新装系统

| 固件与内存 MiB | 重启及关机各次数 | 最慢重启 / 关机 s | 峰值 MiB | 忙占比 | 文件 / 设置 ms |
| --- | --- | --- | --- | --- | --- |
| bios-2048 | 1 | 5.08 / 0.95 | 513.25 | 0.642% | 862 / 546 |
| bios-4096 | 20 | 1.59 / 1.69 | 594.86 | 0.584% | 650 / 557 |
| uefi-2048 | 1 | 1.04 / 0.88 | 510.59 | 0.401% | 431 / 328 |
| uefi-4096 | 20 | 1.34 / 1.69 | 596.03 | 0.526% | 643 / 537 |

每组使用 4 个虚拟处理器、48 GiB 空盘和 1280 × 800 画面，安装后移除光盘并从硬盘启动。每组另用快捷搜索打开 19 个应用入口。共 42 次重启和 42 次关机。耗时从释放确认按钮到 QEMU 进程退出，不包含重新登录。逐次检查来自客机的 QMP 事件。登录后预热 30 秒，再对 30 秒空闲窗口采样。单次首显目标 700 毫秒，具体实测见表。

## 变化与复测

- 通过压缩根文件系统核对 Ming Session、Ming WM、Ming Shell 和文件管理器，无 XFCE 会话。正常密度的三段任务栏高 60 像素，底距 16。开始菜单搜索框四边与键盘焦点均可见。64 组独立布局和安装后的 200% 深色紧凑模式分别验证，装机实测 1024x768、1280x800。大字模式会省略部分长桌面图标标题。
- 菜单行的鼠标、键盘和拖放控制器现在只在操作时取得按钮。复现见 [控件保留对照](https://github.com/bzm2008/ming-os/actions/runs/51948369564)。各做 200 轮纯菜单和混合开关，抽查 20 和 60 个已移出布局的按钮，末次回收后都已释放。
- 已隐藏面板会取消动画并断开临时监听。动效实验使用软件绘制，不能推算实体显示器的刷新率。启动器复用与输入联动见 desktop/shell/ming_shell/menus27.py 及 apps/ming-search。
- 在隔离时间源下，90.57 秒偏差在 0.70 秒内校正。时间服务、同步确认和手动模式分别核对。声音验证覆盖 HDA、私有音频信号、按键和滑块。背光限模拟读写和缺少背光时的反馈。
- 系统升级从 26.4.5 Preview 和 Beta 1 的实际安装分别预备新槽，验证失败回退、成功确认及样本文档摘要。应用可单独更新。更新树仍属于独立实验。
- 浏览器从本机回环页下载带中文和空格文件名的测试 DEB，从文件管理器授权安装，关机后复核软件包和文件摘要。首轮通过安装与卸载的源有 debian、tuna、ustc、aliyun，独立复测通过的有 debian、tuna、ustc、aliyun。备用源实装通过。Steam 仅检查候选和依赖，未验证客户端安装。
- BIOS 与 i440FX 组合、UEFI 与 Q35 组合验证 S3。Q35 与 SeaBIOS 组合通过内核待机，使用虚拟电源键唤醒。早期候选的[一次记录](https://github.com/bzm2008/ming-os/actions/runs/52021966162)在测试端关闭管道时中断。只有客机电源事件与正常进程退出同时满足条件，清理阶段的断管才可单独处理。
- [上一个候选](https://github.com/bzm2008/ming-os/actions/runs/52021015543)在 UEFI 4 GiB 的第 17 次重启等待了 90.99 秒。日志指向 xdg-document-portal.service 退出超时。仅该服务新增 5 秒 [TimeoutStopSec](https://manpages.debian.org/trixie/systemd/systemd.service.5.en.html) 配置。装机后调用真实门户并用 [systemd 用户总线](https://manpages.debian.org/trixie/systemd/org.freedesktop.systemd1.5.en.html) 核对活动状态、覆盖文件及生效值。已有[上游退出问题](https://github.com/flatpak/xdg-desktop-portal/issues/999)仅供排查，不据此断言复现了特定上游死锁。

## 一小时操作与输入延迟

连续 3600.53 秒，100 轮，68 次切换，记录 1204 个资源采样点。首次单列，预热 P50 采用主机读屏区间的上界，P95 同时列出上下界。文件与设置首显、候选显示的 P95 区间跨过目标，无法确认稳定达标。虚拟机功能通过与延迟目标分开判定。

| 操作 | 首次上界 ms | 预热样本 | P50 上界 ms | P95 区间 ms | 目标 ms |
| --- | --- | --- | --- | --- | --- |
| 开始菜单 | 391 | 99 | 392 | 433–496 | — |
| 智能搜索 | 631 | 99 | 215 | 159–226 | 350 |
| 首个候选 | 72 | 30 | 49 | 34–66 | 50 |
| 文件 | 1737 | 33 | 644 | 627–1733 | 700 |
| 设置 | 594 | 33 | 603 | 593–1611 | 700 |

另两台独立安装使用相同的 X11 计时程序。各取 50 个预热样本，候选显示 P95 区间分别为 17.99–20.71 毫秒 和 7.74–60.22 毫秒。区间跨过 50 毫秒时不判定达标。不同测量方式分开统计。

## 频道实播

| 频道 | 本镜像装机后 | 独立 Debian |
| --- | --- | --- |
| CCTV-1 | 通过，推进 1801.20 秒 | 通过，推进 1801.09 秒 |
| CCTV-2 | 未安排 | 通过，推进 1800.86 秒 |
| CCTV-5 | 未安排 | 站点地区限制 |
| CCTV-13 | 通过，推进 1801.98 秒 | 通过，推进 1801.14 秒 |

遇到站点限制即停止该频道，不记录节目内容。软件包版本、时段和出口地区可能影响复现。

## 适用边界

处理器专项覆盖 core2duo、Westmere、SandyBridge、Haswell-noTSX、Opteron_G3 的虚拟指令集。龙芯 loong64 与 ARM64 各有独立内核和离线 QEMU virt 桌面技术预览，只验证引导、桌面与文件操作。RISC-V 仅核对依赖清单。实体主板、旧 GPU、音频输出、内屏及 DDC/CI、休眠耗电、真实账号与生产升级仍需另验。

## 可复核记录

| 验收内容 | GitHub Actions 运行编号 |
| --- | --- |
| 离线安装、登录和电源 | [52026451619](https://github.com/bzm2008/ming-os/actions/runs/52026451619) |
| 大字、分屏和窗口回归 | [52027736378](https://github.com/bzm2008/ming-os/actions/runs/52027736378) · [52026451371](https://github.com/bzm2008/ming-os/actions/runs/52026451371) · [52026451579](https://github.com/bzm2008/ming-os/actions/runs/52026451579) · [52026451626](https://github.com/bzm2008/ming-os/actions/runs/52026451626) |
| 桌面、控件释放及动画 | [52026451186](https://github.com/bzm2008/ming-os/actions/runs/52026451186) · [52026451262](https://github.com/bzm2008/ming-os/actions/runs/52026451262) · [52026451309](https://github.com/bzm2008/ming-os/actions/runs/52026451309) · [52027736388](https://github.com/bzm2008/ming-os/actions/runs/52027736388) |
| 输入法与两次像素取样 | [52026451251](https://github.com/bzm2008/ming-os/actions/runs/52026451251) · [52026451310](https://github.com/bzm2008/ming-os/actions/runs/52026451310) · [52027736259](https://github.com/bzm2008/ming-os/actions/runs/52027736259) · [52027736350](https://github.com/bzm2008/ming-os/actions/runs/52027736350) · [52027785256](https://github.com/bzm2008/ming-os/actions/runs/52027785256) |
| 联网、商店及本地 DEB | [52027736426](https://github.com/bzm2008/ming-os/actions/runs/52027736426) · [52027736239](https://github.com/bzm2008/ming-os/actions/runs/52027736239) · [52027736263](https://github.com/bzm2008/ming-os/actions/runs/52027736263) · [52027736306](https://github.com/bzm2008/ming-os/actions/runs/52027736306) |
| 多盘及移动设备 | [52027736292](https://github.com/bzm2008/ming-os/actions/runs/52027736292) |
| 时钟、音量、背光与睡眠 | [52027736411](https://github.com/bzm2008/ming-os/actions/runs/52027736411) · [52027736276](https://github.com/bzm2008/ming-os/actions/runs/52027736276) · [52027736400](https://github.com/bzm2008/ming-os/actions/runs/52027736400) · [51926190174](https://github.com/bzm2008/ming-os/actions/runs/51926190174) |
| 两代系统升级和故障回退 | [52027736281](https://github.com/bzm2008/ming-os/actions/runs/52027736281) · [52027736328](https://github.com/bzm2008/ming-os/actions/runs/52027736328) |
| 应用更新、提醒及推迟 | [52026451339](https://github.com/bzm2008/ming-os/actions/runs/52026451339) · [52027736247](https://github.com/bzm2008/ming-os/actions/runs/52027736247) · [52027736395](https://github.com/bzm2008/ming-os/actions/runs/52027736395) |
| 系统增量树和启动实验 | [52027736394](https://github.com/bzm2008/ming-os/actions/runs/52027736394) · [52027736404](https://github.com/bzm2008/ming-os/actions/runs/52027736404) |
| 五档指令集、图形及限速 | [52027736279](https://github.com/bzm2008/ming-os/actions/runs/52027736279) · [52027736241](https://github.com/bzm2008/ming-os/actions/runs/52027736241) · [52027736264](https://github.com/bzm2008/ming-os/actions/runs/52027736264) · [52027736235](https://github.com/bzm2008/ming-os/actions/runs/52027736235) · [52027736209](https://github.com/bzm2008/ming-os/actions/runs/52027736209) |
| 浏览器、录屏与频道诊断 | [52026451170](https://github.com/bzm2008/ming-os/actions/runs/52026451170) · [52027736434](https://github.com/bzm2008/ming-os/actions/runs/52027736434) · [52026451254](https://github.com/bzm2008/ming-os/actions/runs/52026451254) · [51928172917](https://github.com/bzm2008/ming-os/actions/runs/51928172917) · [52026451348](https://github.com/bzm2008/ming-os/actions/runs/52026451348) |
| 软件源和应用验证 | [52026451173](https://github.com/bzm2008/ming-os/actions/runs/52026451173) · [52026681002](https://github.com/bzm2008/ming-os/actions/runs/52026681002) · [52026451260](https://github.com/bzm2008/ming-os/actions/runs/52026451260) |
| 安装界面和其他架构 | [52026451242](https://github.com/bzm2008/ming-os/actions/runs/52026451242) · [52026451197](https://github.com/bzm2008/ming-os/actions/runs/52026451197) · [51919520333](https://github.com/bzm2008/ming-os/actions/runs/51919520333) |

解压离线验收包并独立核对获取来源后，用 Python 3.11 或更高版本在包内执行下面的只读检查。此步骤复算证据，不启动虚拟机。相应构建和测试脚本保存在表中工作流对应的提交。

~~~sh
python3 -IB recheck.py ../ming-os-27.0.0-beta.2-amd64.iso --ports ../国产平台
~~~
