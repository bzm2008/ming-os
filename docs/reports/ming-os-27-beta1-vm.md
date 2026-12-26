# Ming OS 27.0.0 Beta 1 虚拟机验收交接

## 镜像身份

| 项目 | 验收基线 |
| --- | --- |
| 源码 | [9c14c1adf7b6818c1db467151c36a6cadce91e33](https://github.com/bzm2008/ming-os/tree/9c14c1adf7b6818c1db467151c36a6cadce91e33) |
| 构建 | [51907614425](https://github.com/bzm2008/ming-os/actions/runs/51907614425) |
| 构建编号 | `2700-beta1-9c14c1adf7b6-20261226T061659Z` |
| 文件 | `ming-os-27.0.0-beta.1-amd64.iso`，1,675,128,832 字节 |
| SHA-256 | `48e140e77444ecc43c2b6cdeab9bff9cb017c3cd7aed6c51d2e30be557cdc913` |
| 用途 | `vm-test`，`release_eligible=false`。没有生产发行签名，未改动已有 OTA 渠道。 |

镜像内桌面由 Ming Session、Ming WM、Ming Shell 提供。根文件系统和已安装包的核查未发现 XFCE 会话、窗口管理器、面板或 Thunar。仓库中仍保留旧版安装脚本、历史说明和迁移测试，核查时应以实际压缩根文件系统为准。

## 变化与排错入口

- 桌面分组、全屏和搜索从 `1f14ef7` 进入集成。快捷键抓取后要同时检查 WM 记录的活动客户、实际输入焦点、窗口是否可见以及画面边缘。遇到开启全屏后只有三段栏消失，参见 `2df208c` 与 [完整桌面会话回归](https://github.com/bzm2008/ming-os/actions/runs/51907614404)。
- 任务栏的更新提醒读取共享摘要。应用候选来自 APT，用户授权后由 `apps/ming-updates/installer.py` 核对确切版本、占用状态和依赖计划。镜像修复仓库、独立的铭荼发行链、系统恢复槽分别管理。真实发布前还需要验证新渠道、撤回及密钥交接。
- 账户服务在 `system/ming-ai`，能力列表与图形设置共用 `assets/ming_sca_settings.py`。智能搜索确认后发送显示过的请求，发送及回答前校验账户版本与应用权限。测试用同名模拟账户切换、撤销和退出，不涉及真实订阅。
- 针对早期候选的 90 秒重启，查明等待来自蓝牙媒体代理。只对该代理设置四秒停止超时，保留其他服务正常退出时间。检查 `tools/vm27/slow_power.py` 和每笔 QMP 事件，避免将主机中止或超时视为成功。
- 无线连接及本地 DEB 要经过图形界面与独立回读。只看到“已连接”或“已安装”的提示还不足以证明真正完成。验收记录同时包含模拟热点、NetworkManager、DHCP 或软件包数据库的核对结果。

## 同一 ISO 的基础验收

四个全新磁盘从 Live 启动，经过图形安装、移除光盘、冷启动和图形登录。每组验证主应用、全局搜索、18 个附加入口和电源动作。普通模式各组登录后等待 30 秒，每两秒取一次内存和累计 CPU 计数，共 16 个采样点。表中电源耗时为确认至虚拟机退出的最大值，之后另行引导并检查登录。

| 固件与内存 | 重启 / 关机轮数 | 最慢重启 / 关机（秒） | 内存峰值（MiB） | CPU 忙碌率 | 文件 / 设置首显（毫秒） |
| --- | --- | --- | --- | --- | --- |
| BIOS 2 GiB | 1 / 1 | 0.83 / 0.83 | 487.762 | 0.5259% | 417 / 323 |
| BIOS 4 GiB | 20 / 20 | 1.03 / 0.93 | 578.066 | 0.4673% | 417 / 323 |
| UEFI 2 GiB | 1 / 1 | 0.83 / 0.79 | 490.398 | 0.4758% | 516 / 422 |
| UEFI 4 GiB | 20 / 20 | 0.93 / 0.93 | 584.301 | 0.4593% | 417 / 328 |

**同一版本的轻量模式** 在两台独立 BIOS 来宾上经过真实设置开关、任务卡片切换、重启及偏好回读。2 和 4 GiB 组内存峰值分别为 494.438 和 588.375 MiB。轻量模式停止窗口缩略图读取并减少动效，本轮没有显示出稳定的空闲内存降幅。

## 专项证据

| 范围 | 观察和边界 |
| --- | --- |
| [桌面](https://github.com/bzm2008/ming-os/actions/runs/51908404220) · [轻量模式](https://github.com/bzm2008/ming-os/actions/runs/51908404260) | 拖动分组、打开、重启后持久化、锁屏和解锁、首次 F11、键盘及底边显示与收起。 |
| [中文输入](https://github.com/bzm2008/ming-os/actions/runs/51909897330) | 离线输入 wangluo，提交「网络」，从首项进入网络与蓝牙。 |
| [虚拟无线电](https://github.com/bzm2008/ming-os/actions/runs/51908404299) | 双无线电隔离模拟 WPA2，输入框、关联与 DHCP。未使用物理无线网卡。 |
| [USB 本地包](https://github.com/bzm2008/ming-os/actions/runs/51908404241) · [联网商店](https://github.com/bzm2008/ming-os/actions/runs/51908404197) | 图形授权安装临时 DEB，真实下载并打开 FileZilla 3.68.1-1。 |
| [自动提醒](https://github.com/bzm2008/ming-os/actions/runs/51908404251) · [稍后提醒](https://github.com/bzm2008/ming-os/actions/runs/51912158870) | 系统登录后约 102 秒观察到隔离测试包角标，安装后消失。独立来宾保存四小时延迟，断网重启后核对到期时间，未等满四小时。 |
| [真实旧系统](https://github.com/bzm2008/ming-os/actions/runs/51908404262) | 使用已发布的 26.4.5 Preview 原镜像安装，离线输入同一 Beta ISO。模拟不匹配后退回 A，干净路径确认 B、重启再登录。两条路径的合成文档摘要一致。 |
| [多盘与恢复](https://github.com/bzm2008/ming-os/actions/runs/51910939967) | 额外内置虚拟数据盘与 USB 分离，跨盘复制中断，启动时离线拒绝，接回时更换总线和挂载点，核对恢复文件。这里直接调用镜像中的存储与备份模块。 |
| [Papyrus](https://github.com/bzm2008/ming-os/actions/runs/51908003183) | 临时签名源缺失负载时旧版及草稿保留。恢复后独立升级并导出 DOCX，旧程序在副本上读取新旧两份草稿。 |
| [源可用性](https://github.com/bzm2008/ming-os/actions/runs/51908129354) · [Debian 应用](https://github.com/bzm2008/ming-os/actions/runs/51908489329) | Debian 官方、清华和中科大均完成安装、运行、卸载。阿里云更新索引滞后。星火番茄钟启动通过，厂商 DBeaver 到首次设置页。Steam 缺少 32 位依赖。 |
| [原生与账户](https://github.com/bzm2008/ming-os/actions/runs/51907614405) | 独立 Debian 图形环境测五种尺寸、合成录屏及办公、模拟登录与撤权。旧电脑实机、真实账户和外接硬件尚待验收。 |

## 若蘅直播的已知边界

[安装后实播](https://github.com/bzm2008/ming-os/actions/runs/51911405723)在两台新装虚拟机上分别运行。CCTV-13 播放进度 1,800.09 秒，分辨率 1280 × 720，45,440 帧，未测得丢帧和停顿。898 次采样均观察到音轨、前进的播放时间和虚拟 HDA 输出活动。CCTV-1 未出现可见播放器，因此实播工作流整体标记为失败。两台各自的离线合成音视频解码均通过。

[独立 Debian 浏览器环境](https://github.com/bzm2008/ming-os/actions/runs/51907614354)中，CCTV-2 和 CCTV-13 均通过 30 分钟实播。CCTV-1 在得到 122.34 秒播放进度后失去可见播放器，CCTV-5 返回明确的地区限制。此前[同版本浏览器](https://github.com/bzm2008/ming-os/actions/runs/51903716943)也曾完整播放 CCTV-1。另在[同一运行器](https://github.com/bzm2008/ming-os/actions/runs/51909527227)先后验证原版 ESR 和若蘅，均未发现 CCTV-1 的可见播放器。保留不稳定结论，未绕过地区限制。未记录节目画面或声音。

## 更新树的实测范围

[增量传输](https://github.com/bzm2008/ming-os/actions/runs/51908404183)对比 Alpha 4 与同一 Beta 1 镜像的完整 `/usr`，两次签出共享 65,417 个普通文件。测试服务通过回环 HTTP 返回了 30,435,724 字节正文，客户端增加 112,717,824 字节实际占用。目录离线切回后清单一致。该流量只代表测试的两个版本与目录范围。

[完整根目录冷启动](https://github.com/bzm2008/ming-os/actions/runs/51914181401)是独立的虚拟机原型。从两个已核对的镜像中提取目录，排除启动时动态生成的设备节点，对两份 OSTree 提交签名、验签并校验清单、权限和链接。两份签出目录共享 70,865 条普通文件路径。两份目录装在同一只读实验介质中，关闭网络且不附加可写磁盘。按 Alpha 4、Beta 1、Alpha 4 的顺序冷启动三次，均到达 Ming 试用桌面并成功打开文件管理器。核对两份原镜像的内核、构建标识、窗口管理器与文件管理器摘要，确认实际切换及返回。

- QEMU 直接传入对应的内核，试验用的[初始内存文件系统](https://docs.kernel.org/driver-api/early-userspace/buffer-format.html)追加启动脚本，写入仅落到临时层。冷启动由测试程序指定目标，没有把新部署写入已装机的启动项。
- 此模拟不覆盖持久化 HOME、系统配置合并、[原生 OSTree 引导管理](https://ostreedev.github.io/ostree/deployment/)、第三方驱动或实际断电。ISO 仍使用已完成旧版回退测试的 A/B，应用可单独更新。
- 原型仅在隔离 CI 中运行。入口为 `tools/beta27/boot-tree`。临时签名材料留在一次性运行器，验收包只包含核对结果、公开指纹和截图。

## 复核办法

验收压缩包与 ISO 分开交付。先检查 ISO 的 SHA-256，再核对压缩包内的 `CONTENTS.sha256`。把 ISO 的副本放在解压后的 `media` 目录，在解压目录执行以下只读命令。使用 Python 3.11 或更高版本。

```sh
python3 -IB verify.py media vm --supplemental cases
```

比对输出和 `result.json`。复核器验证文件摘要、引导项、镜像身份、每轮虚拟机磁盘拓扑、客体事件、冷启动窗口观测、内存与 CPU 原始计数、独立专项回执。它不会启动应用、访问网络、改变本机配置或重新测量性能。工作流产物会过期，长期复核应保留本地 ISO、验收包和校验文件。
