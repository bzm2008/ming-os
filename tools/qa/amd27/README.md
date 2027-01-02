# Ming OS 27 AMD 旧平台兼容专项

## 现有证据与边界

RC 1 集成 02 的专项运行 [52106139467](https://github.com/bzm2008/ming-os/actions/runs/52106139467) 使用 KVM 限制 CPUID，验收了 Core2、Westmere、Sandy Bridge、Haswell 和 `Opteron_G3` 五组双核，BIOS、2 GiB，标准 VGA、VirtIO 或 QXL 虚拟显卡。交付报告和原存档的 `ming27-compat-opteron/compat.json` 显示，G3 暴露 SSE2、不暴露 SSSE3、SSE4.1、SSE4.2、AVX、AVX2，中文输入与 720p 合成片段解码通过，软件渲染为真，浏览器观察到至少 60 个视频帧。原记录未测 SSE4a，也未标明真实 AMD 宿主或实体 AMD 设备。这些旧结果保留在 RC 1 存档中，不作为 RC 2 的通过证据。

Ming OS 的 Debian 13 amd64 基础架构按 x86-64 psABI v1 规划。当前最低实验配置仍含 SSE3、CX16、LAHF/SAHF 长模式、NX 等明确要求。更早的 K8 修订版本、32 位 Athlon XP/旧 Sempron、不同微码和芯片组的情况不在本次承诺范围。每个第三方软件也可能有更高的指令集最低要求，应按该软件独立验收。

本轮 AMD 配置统一使用 QEMU TCG 执行指定的来宾指令集。即使 CI 宿主为 Intel，也不需要宿主具有 AMD SSE4a。TCG 不能替代 AMD-V 效率、CPU 微架构与勘误、主板 BIOS、芯片组、核显、整机散热、实际功耗或实体机休眠的测量。原五组继续使用 KVM；其能力受宿主支持的指令集限制。

## RC 2 矩阵

以下列出验收矩阵。是否通过以同一候选的独立回执为准。`short` 先跑首尾两种配置，`full` 再跑全部 12 个配置。均为双核、48 GiB 新建独立虚拟磁盘，Live 与首启用标准 VGA 无网络，第二次启动用表内虚拟显卡并启用隔离的私有 DHCP。

| 配置 | QEMU CPU 模型（排除的扩展见下） | 实验代际 | SSSE3 / SSE4a / SSE4.2 | AVX / AVX2 | FMA3 / F16C | 固件、内存 | 第二次启动显卡 |
|---|---|---|---|---|---|---|---|
| `amd-k8` | `Opteron_G2-v1` | 后期 AMD64 K8，Athlon 64/X2 指令子集 | 否 / 否 / 否 | 否 / 否 | 否 / 否 | BIOS 2 GiB（short）、UEFI 4 GiB | std |
| `amd-k10` | `phenom-v1` | Phenom/K10，Llano CPU 指令子集 | 否 / 是 / 否 | 否 / 否 | 否 / 否 | BIOS 2 GiB | std |
| `amd-bobcat` | `phenom-v1,ssse3=on` | Bobcat/Ontario/Zacate 指令近似 | 是 / 是 / 否 | 否 / 否 | 否 / 否 | UEFI 2 GiB | std |
| `amd-fx` | `Opteron_G4-v1,xsaveopt=on` | Bulldozer/FX Family 15h 指令子集 | 是 / 是 / 是 | 是 / 否 | 否 / 否 | BIOS 4 GiB | QXL |
| `amd-piledriver` | `Opteron_G5-v1,xsaveopt=on` | Piledriver/Vishera、Trinity CPU 指令子集 | 是 / 是 / 是 | 是 / 否 | 是 / 是 | UEFI 2 GiB | std |
| `amd-zen` | `EPYC-v1` | 初代 Zen CPU 指令子集，覆盖早期 Ryzen 代表性指令 | 是 / 是 / 是 | 是 / 是 | 是 / 是 | UEFI 4 GiB（short） | VirtIO |

**FX 和 Piledriver 模拟范围**　[首次完整运行](https://github.com/bzm2008/ming-os/actions/runs/52138969613) 的 G4 BIOS 与 G5 UEFI 停在 Live 启动。使用同一份联调 04 内核做无磁盘、无网的 TCG 早期启动对照，关闭三项未实现的扩展后，两种模型均在 52 秒观察期内未完成双核初始化。单独增加 XSAVEOPT 后，两种模型都在约 9 秒到达双核初始化。该现象与 [QEMU 上游问题 4750](https://gitlab.com/qemu-project/qemu/-/work_items/4750) 的描述相符。复测明确记录附加的 XSAVEOPT，仍验证原表的所有指令和实际来宾报告。这个调整只影响两种虚拟 CPU，不改系统内核或启动参数，不代表未经调整的两种模型、早期同名芯片或真实机器已通过。原始模拟器失败单列保留。

QEMU 的 `athlon-v1` 为旧的 32 位模型，不能代表 Athlon 64。选择 `Opteron_G2-v1` 作为明确具备 AMD64 的后期 K8 代理。`amd-bobcat` 保留 Phenom 的 CPUID family 0x10，并增加 Bobcat 代表性的 SSSE3，报告明确标注近似，不伪造 Bobcat 型号。Llano 未模拟其 APU GPU。Piledriver 和 Bulldozer 的硬件支持 FMA4/XOP，Piledriver 还支持 TBM，但 Ubuntu 所用 QEMU 8.2 的 TCG 未实现这三项，相关模型显式排除这些扩展。具备 FMA4/XOP/TBM 的硬件和相关代码路径需另外测试。Jaguar/Puma、Carrizo/Bristol Ridge、每个独立 Ryzen 型号也没有逐一仿真。其具备的部分指令在矩阵中已有交集，不能据此宣告这些 SKU 通过。

旧五组仍按原有固件、2 GiB、双核、CPU 与虚拟显卡组合运行，原 `SSE4.2/AVX/AVX2` 通过条件保持不变。`short`/`full` 无法将 AMD 模拟结果混入实体硬件统计。

## 每组通过条件和证据

1. GitHub API 确定原始 ISO 构建运行的仓库、分支、commit、构建工作流和成功的 `image` job。仅获取以该 commit 命名的 artifact。`build.json` 同时符合 `27.0.0-rc.2`、`amd64`、`vm-test`、`release_eligible:false`、固定 SHA-256、文件字节数和对应 build ID，且 `audit.json` 通过。`run.py` 对 ISO 全量重新计算 SHA-256，安装后从 A/B 测试盘读回相同构建身份，复核家目录与空白备用槽。失败时没有通过标记。
2. 受限制的 CPU 下经过正常 Live 安装、用随机测试口令首次登录并退出首次设置。以真实 GUI 操作打开文件管理器、Ming Store、铭录、Papyrus、系统设置、智能搜索、铭荼、任务概览和开始菜单。检查原窗口品牌和稳定图像规则。输入法实际取消组合、输入拼音 `wangluo`、提交「网络」，打开网络设置，关闭应用并正常从电源菜单关机。保存截图、输入证明及第一次应用显示时间。此处的 Papyrus 仅核对原入口可启动，办公文档保真另行测试。
3. 第二次开机使用对应虚拟显卡和受限虚拟 LAN。在本地用户会话逐核读 `/proc/cpuinfo`，对照表内特征、SSE4.1、POPCNT、基础长模式等，并观察从来宾读取的真实 MemTotal、BIOS/UEFI 状态。QMP 验证安装后两个启动轮次启用了请求的 KVM 或 TCG 加速器。无法提供所需 CPU flags 或来宾安装失败应保留诊断并标为失败，不通过删除判据处理。
4. 标准 VGA AMD TCG 组必须实际观察到 Cairo、DRM 与 Mesa 软件 GL。VirtIO/QXL 的软件 GL、render node、DRM、驱动绑定单独记录。不附加 AMD GPU 主机设备。检查本候选中 Radeon/AMDGPU 开源内核模块和对应固件文件是否存在，记录两模块是否加载；模块和固件有库存只代表供应，不证明任一 Radeon GPU 已经能运行。真实旧显卡测试仍需 DRI/驱动探测、软件/硬件渲染切换、多个输出和兼容启动，复用既有兼容图形专项。
5. 局域网仅 `restrict=yes`，验证虚拟 DHCP；使用 ffmpeg 在来宾生成 100 帧无音频的测试图样。Firefox 实际打开 1280×720 本地文件并报告至少 60 个解码显示帧，不为此连接外部媒体。AMD TCG 组在截图后对唯一受测 Firefox 进程的窗口发出 WM 正常关闭请求，验证窗口消失与退出码 0，之后正常关机。记录帧下界和原始耗时，不把 TCG 的耗时解释为真实老 CPU 的帧率或性能，也不放宽其他专项的 10 秒电源验收指标。
6. 产物保留 `compat-media-proof.json`、`build.json`、三个 `compat-*-machine.json`、QEMU media 证明、`compat.json`、GUI/中文输入/播放/关闭后截图、虚拟串口筛选记录和正常电源事件。`passed.txt` 只在上述条件均成功后生成。RC 2 的兼容报告以真实完成的行逐项汇总。

## RC 2 历史触发与耗时

仅推进明确的 RC 2 候选后启动。`tools/vm27/compat-candidate` 保留原历史指针，待协调者把它写成一行、换行结尾的四个字段：`RUN_ID SOURCE_SHA ISO_SHA256 ISO_BYTES`。仅提交该路径变更会触发 `short`（K8 BIOS 2 GiB 与 Zen UEFI 4 GiB），源码或测试脚本自身的更改不自动触发。完整矩阵可以把同一行增加明确的第五字段 `full`，再次提交候选指针。也可在 GitHub 已提供该工作流手动触发入口时执行：

```sh
gh workflow run ming-27-compat.yml --repo bzm2008/ming-os --ref codex/ming-os-27-rc2 -f mode=full
```

旧运行来源和旧版本均被 RC 2 工作流拒绝。每个任务新建临时磁盘，KVM 任务时限 25 分钟，TCG 任务时限 65 分钟，工作流准备矩阵时限 5 分钟。TCG 容许更长安装界面和视频检测预算，但每个测试均有限额。真实兼容性专项之前，不需要在 Mac 下载 ISO、修改 Windows 日用机或任何实体机环境。

离线单测命令（仅测试观察逻辑、矩阵、候选绑定、指令验证、QEMU 参数与正常退出边界）：

```sh
python3 -B -m unittest discover -s tests -p test_amd27.py -v
```

## 后续实体机证据等级

| 等级 | 证据 | 当前状态 |
|---|---|---|
| TCG 指令模拟 | 表内 CPU 指令、实际来宾安装/应用/关机，虚拟显卡 | RC 2 脚本已准备，待 CI |
| KVM CPUID 限制 | 原五组，用宿主指令执行经限制的 CPUID | RC 1 通过，RC 2 待重新运行 |
| 真实 AMD 宿主 VM | 授权的 AMD Linux 宿主，记录物理 CPU 型号、`AuthenticAMD`、QMP KVM 实际启用和来宾 flags | 未提供本轮授权宿主，待验证 |
| 实体主板和 GPU | 专用空盘或测试机，型号、固件版本/启动模式、芯片组/GPU/驱动，安装、声网屏与外设、硬件加速、睡眠及恢复、资源和稳定性 | 待授权实体机。日用 5700U 保持现状 |

## 一手参考

- [QEMU CPU 模型文档](https://www.qemu.org/docs/master/system/qemu-cpu-models.html) 的命名模型、KVM CPUID 配置和 AMD Opteron G1/G2/G3/G4/G5、EPYC 世代对应。具体模型和 TCG 可用扩展以 [QEMU v8.2.0 源文件 target/i386/cpu.c](https://gitlab.com/qemu-project/qemu/-/blob/v8.2.0/target/i386/cpu.c) 中 `TCG_EXT_FEATURES`、`TCG_EXT3_FEATURES`、`TCG_7_0_EBX_FEATURES` 及各模型定义为准。
- [AMD Athlon 64 产品资料，24659](https://www.amd.com/content/dam/amd/en/documents/archived-tech-docs/datasheets/24659.PDF) 第 1 页说明 AMD64、SSE2 和 Rev E 后的 SSE3。该修订差异是本轮不承诺早期 K8 的依据。
- [AMD Family 10h/12h 软件优化手册，40546](https://www.amd.com/content/dam/amd/en/documents/archived-tech-docs/software-optimization-guides/40546.pdf) 涉及 Family 10h/12h 的 AMD64 及 SSE/SSE2/SSE3/SSE4a。
- [AMD FX Family 15h 00h–0Fh 数据资料，49686](https://www.amd.com/content/dam/amd/en/documents/archived-tech-docs/datasheets/49686_15h_Mod_00h-0Fh_FX-Series_PDS.pdf) 第 4 页列出 Bulldozer 指令。另见 [Family 15h 10h–1Fh Athlon 产品资料，52422](https://www.amd.com/content/dam/amd/en/documents/archived-tech-docs/datasheets/52422_15h_Mod_10h-1Fh_Athlon_PDS.pdf) 第 4 页的 Piledriver 类指令。
- AMD 自己发布的 [GDC 2017 Ryzen CPU Optimization](https://gpuopen.com/download/GDC2017-Optimizing-For-AMD-Ryzen.pdf) 第 12 页的历代扩展矩阵包含 Phenom II、Llano、Bobcat、Jaguar、Bulldozer、Piledriver、Steamroller、Excavator 与 Zen，可核对无 AVX、AVX、AVX2 的代际差异及 Bobcat 的 SSSE3。
- [Debian 13 amd64-baseline-support 的官方说明](https://packages.debian.org/trixie/amd64-baseline-support) 对应 x86-64 psABI v1；[Debian trixie 发布信息](https://www.debian.org/releases/trixie/) 界定 i386 为 amd64 的兼容架构使用。

### 临时启动选项对照

两种 Family 15h 模拟器配置有独立的定向复核。仅当联调 04 光盘的固定 SHA-256、原菜单以及 Linux 与 initrd 参数行全部匹配时，在本次 Live 启动项末尾加入 `noxsave`。按两种固件分别复核原始参数和修改后的完整参数画面，保留截图与摘要，其他画面不能继续。这个 [Linux 内核启动选项](https://www.kernel.org/doc/html/latest/admin-guide/kernel-parameters.html) 在安装介质的本次会话中改用传统的浮点与 SSE 状态。不会改变光盘、安装器、授信机制、虚拟 CPU 型号或最终磁盘的启动参数。

首次硬盘启动从空白测试盘的实际安装结果进入。第二次硬盘启动必须查明内核命令行无 `noxsave`、双核均有 AVX、XSAVE、XSAVEOPT，两代之间的 FMA/F16C 差异保持且均不提供 AVX2。桌面、应用、输入、隔离网络、合成视频和关机检查保持原有门槛。此测试独立于默认启动，不能给默认方式或实际 AMD 硬件背书。只用 GitHub Actions 的测试虚拟机，不改变用户机器。

### 独立的 VirtIO GL 虚拟显卡配置

两组 CPU 型号、内存、固件和指令要求不变，使用原版光盘菜单与默认内核参数。独立验证三个阶段都挂载 VirtIO GL 的虚拟机，要求每次启动核对设备和网络、在来宾内读回真实 VirGL、DRM 与渲染节点，以及中文输入、七个应用、网络、视频、正常关闭和关机。没有宿主物理 GPU 直通，宿主在独立 Xvfb 中使用 llvmpipe。只记录该虚拟硬件组合的结果，不能给标准 VGA、QXL 的失败项或实体机授予通过。

QEMU 在 GL 扫描输出模式可能无法从普通显示缓冲区截图。仅当 QMP 明确返回 no surface 时，在独占的无外部网络测试容器里提取同一非特权 QEMU 的实际 X11 客户区。检查显示器尺寸、进程归属、窗口唯一性与未缩放画面；安装账户和密码输入仍只在临时内存或测试私有目录校验，不导出输入内容。

### 驱动证据

在 [Linux 6.12 virtgpu](https://github.com/torvalds/linux/blob/v6.12/drivers/gpu/drm/virtio/virtgpu_drv.c) 中，DRM 以虚拟设备的父设备注册。探针从本张 DRM 卡出发，检查直接驱动或其 PCI 传输设备下的实际子设备。要求子设备的驱动符号链接解析为 `virtio_gpu`，且按 [VirtIO 设备号定义](https://github.com/torvalds/linux/blob/v6.12/include/uapi/linux/virtio_ids.h) 实测设备号为 16。单独加载了模块、存在其他卡或 PCI 传输功能均不够，还要确认 VirGL、原生分辨率、渲染节点、设备呈现和播放结果。仅输出布尔信号。

[原始运行](https://github.com/bzm2008/ming-os/actions/runs/52216504950) 两个任务均到达检测结束。直接驱动名称检查不支持这条父子设备关系，均判失败。新运行独立取证，不回填旧记录。

### 解码与可见画面

[52218889782](https://github.com/bzm2008/ming-os/actions/runs/52218889782) 两台的回调、驱动和退出检查通过，但两张实际播放区均近乎全灰，不能据此认定画面正常。后续对照仍要求原 CPU、未改参数的真实安装、应用、输入、隔离网络、实测帧数与正常关机。在此基础上，主机通过 FFmpeg testsrc2 和不使用汇编优化的 x264 生成无声 720p 本地合成片，按三个位置实际解码核对内容和变化，确认 SHA-256 后才送入一次性测试系统。保留来宾原来自己编码的样片做故障定位，不把它当作正常片源。

浏览器读取独立片源。宿主在同一次播放中读取三个真实窗口帧，排除标题栏、指针、控件和时钟，要求视频内部有至少五组色相、连续变化和帧回调。原来宾生成的样片在来宾和主机分别复查，不上传任何音视频文件。公开结论须区分编码器、解码器、可见呈现和回调数量。这项对照只在受控的测试分支运行。


## RC 3 公测候选的独立矩阵

RC 3 的工作流只在指定分支 `codex/ming-os-27-rc3` 上修改
`tools/vm27/compat-rc3-candidate` 后触发。旧 RC 2 的触发和证据文件保持原样。
使用全新构建的 `27.0.0-rc.3` / `beta-candidate` / `amd64` 工件，
核对构建运行、发布格式回执、提交、字节数和整个 ISO 的 SHA-256。
本测试无需发布、生产签名或测试人员身份。`release_eligible` 是候选构建格式的字段，
并不代表通过本矩阵、已有正式签发或面向用户的授权。

保留上述原有 12 种 CPU、内存、固件及显卡组合，并增加三个独立配置：

| 行 ID | CPU/固件/内存 | 三次启动的虚拟显卡 |
|---|---|---|
| `amd-fx-bios-4096-std` | G4/BIOS/4 GiB | std、std、std |
| `amd-fx-bios-4096-virgl` | G4/BIOS/4 GiB | VirtIO GL、VirtIO GL、VirtIO GL |
| `amd-piledriver-uefi-2048-virgl` | G5/UEFI/2 GiB | VirtIO GL、VirtIO GL、VirtIO GL |

原 `amd-fx-bios-4096-matrix` 仍以 std 安装、首启及 QXL 专项验收；
原 `amd-piledriver-uefi-2048-matrix` 全程 std。五行都必须使用正常启动菜单，无临时 FPU 或兼容图形参数，无首次安装器失败后重试。
保留旧 CPU flags、真实安装、程序启动、中文输入、本地视频 60 帧下界、
正常浏览器退出、隔离网络、关机和三次 QMP 显卡读回规则。

所有五个 Family 15h 行额外执行独立 720p 彩色参考视频真实窗口三帧核对，
并使用已安装铭录应用的 GTK 录制操作与真实桌面 X11 屏幕截取路径。
应用一次性开启低资源录制选项，录制六色移动合成画布（无音频），
要求完整结束、应用时间线读回原录制、拆分成两个不相邻的 45 帧片段、实际导出 90 帧 MP4。
宿主从关闭后的隔离 VM 读回文件，经 FFmpeg 通用解码路径验证三个时间点的色相与运动、
实际帧数、尺寸、文件摘要、原录制保留以及来宾使用的安装版模块摘要；同时保留画布和导出完成画面。
只输出摘要、帧指标和测试画面，原始视频保留于一次性测试目录并随该目录清除。
每行还分析两次已安装系统启动的日志和三个虚拟串口，实际 SIGILL/invalid opcode 等事件不可通过；
首次硬盘启动没有串口输出时，仍必须具有两个已安装启动的持久日志。
该测试包含正常编码与导出功能，不代表音频同步、硬件加速录制或实体 AMD 的性能验证。

协调者提交一个换行结尾的单行标记：

```text
RUN_ID SOURCE_SHA ISO_SHA256 ISO_BYTES family21
```

第五字段允许 `family21`（上述五行）、`baseline`（其余十个原有行）、`full`（全部十五行）、
`short`（原 K8 BIOS 与 Zen UEFI），或者一个完整矩阵行 ID（只复测该行）。
可使用 `python3 -B tools/qa/amd27/matrix.py full` 列出全部 ID。两个分组须使用同一个四字段候选。
不同运行不能自动替换旧失败的证据，需在汇总中明确对应工件、来源及本次结果。
每个虚拟机独立安装及删除隔离虚拟磁盘。TCG 作业最长 85 分钟，KVM 作业最长 25 分钟。
CI 证据工件名使用 `ming27-compat-<行 ID>`，其中 `compat-signals.json` 和五行的
`compat-color.json`、`compat-recorder.json` 等各有独立通过门槛。
