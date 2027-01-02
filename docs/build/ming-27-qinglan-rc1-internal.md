# Ming OS 27 青岚流光 RC 1 第二次内部构建

适用于后续开发的验收索引。完整的启动和升级记录另存于内部交付包。该镜像仅供临时虚拟机测试，未发布到生产更新或下载渠道。

## 身份与范围

- 构建号为 `2700-rc1-00a0b2e126e2-20261227T120220Z`，技术版本为 `27.0.0-rc.1`。
- 镜像源码为 [00a0b2e126e2](https://github.com/bzm2008/ming-os/tree/00a0b2e126e20121c8964e774e8eacc4f98d55c3)，构建和四机装机记录见 [Actions 52104996060](https://github.com/bzm2008/ming-os/actions/runs/52104996060)。
- amd64 ISO 共 1,677,533,184 字节，SHA-256 为 `96ae6b7820f3ed0ccf5aca77d4b7d180c7e48235c47f196a246de22cb6fc2376`。
- [独立复核](https://github.com/bzm2008/ming-os/actions/runs/52110142550)重新读取完整镜像和四组虚拟机记录。BIOS、UEFI 分别使用 2 和 4 GiB 内存，移除安装介质后检查再次登录、引导和 19 个扩展应用。重启和关机各 42 次，最长 1.49 秒，计时至虚拟机退出。
- 本轮保留 66608b3 的 Beta 2 RC7 交接件与 986965b 的 Beta 3。首次 RC 构建 a69758c 出现额外运行图标，纠错构建重新完成全部安装、回退及专项。

## 检查边界

- [同一虚拟盘中断恢复](https://github.com/bzm2008/ming-os/actions/runs/52108134296)在首次设置中途关机。再次登录回到“我的存储”，保留经典式任务栏。主动跳过或已完成时，正常升级和重新登录均未再次弹出引导。
- 三条 Beta 路径都读回升级后新增的文档、便笺和应用顺序。26.4.5 Preview 路径验证了未保护登录的阻断，完整升级使用已经设置密码并限制旧自动登录服务的测试机。未保证未知第三方数据库的降级兼容性。
- 采用保留 sudo 兼容机制的 A 过渡方案。授权撤销与防火墙状态分开判定，防火墙只读核查返回受限。未接入真实云账户和生产反馈。
- 两组输入法测试各取 50 次热样本。11 次确认在 50 毫秒内，89 次跨过取样界限，未证实 50 毫秒目标。2 GiB 文件首次显示用时 729 和 765 毫秒，高于 700 毫秒目标。见[独立复测](https://github.com/bzm2008/ming-os/actions/runs/52111827103)。
- [直播首轮](https://github.com/bzm2008/ming-os/actions/runs/52105972839)两频道发生时间线重置，复测没有沿用中断前的时长。两频道分别完整通过 30 分钟。CCTV-5 的独立实验受地区限制。
- CoCo Music 0.1.8 是商店的本地安装候选，未预装。测试从上游获取原版 DEB 并核对摘要。两台离线虚拟机各完成 20 次启停和至少一小时合成测试音播放，未验证商业音乐平台。龙芯与 ARM64 为[独立的只读桌面预览](https://github.com/bzm2008/ming-os/actions/runs/52105675344)，均未取得实体设备或安装认证。
- 真实无线网卡、蓝牙、背光、显卡加速、功耗和待机需继续实机验证。完整玻璃模式使用 GTK 局部渐变和高光。

## 同一镜像的验证记录

以下各项按各自范围核对。系统树相关任务只验证实验性传输和启动，不能代替同一资料卷上的 A/B 数据回退试验。

| 范围 | 检查 | 记录 |
| --- | --- | --- |
| 装机和恢复 | 四机安装与电源 | [52110142550](https://github.com/bzm2008/ming-os/actions/runs/52110142550) |
| 装机和恢复 | Beta 1、2、3 升级 | [52105972867](https://github.com/bzm2008/ming-os/actions/runs/52105972867) |
| 装机和恢复 | 26.4.5 Preview 升级 | [52105972857](https://github.com/bzm2008/ming-os/actions/runs/52105972857) |
| 桌面与账户 | 首次设置与三种 Dock | [52105972942](https://github.com/bzm2008/ming-os/actions/runs/52105972942) |
| 桌面与账户 | 开发者授权与撤销 | [52105972853](https://github.com/bzm2008/ming-os/actions/runs/52105972853) |
| 桌面与账户 | 图标分组、锁屏与全屏 | [52105972963](https://github.com/bzm2008/ming-os/actions/runs/52105972963) |
| 桌面与账户 | 小屏和 200% 字号 | [52106139567](https://github.com/bzm2008/ming-os/actions/runs/52106139567) |
| 桌面与账户 | 中文输入与搜索 | [52106139456](https://github.com/bzm2008/ming-os/actions/runs/52106139456) |
| 桌面与账户 | 输入法候选窗时延 | [52106139593](https://github.com/bzm2008/ming-os/actions/runs/52106139593) |
| 桌面与账户 | 轻量模式与重登 | [52106139437](https://github.com/bzm2008/ming-os/actions/runs/52106139437) |
| 装机和恢复 | 内置多盘与外接设备 | [52106139443](https://github.com/bzm2008/ming-os/actions/runs/52106139443) |
| 软件与更新 | 单个应用更新 | [52105972882](https://github.com/bzm2008/ming-os/actions/runs/52105972882) |
| 软件与更新 | 稍后提醒 | [52106139499](https://github.com/bzm2008/ming-os/actions/runs/52106139499) |
| 软件与更新 | 联网安装 FileZilla | [52105972922](https://github.com/bzm2008/ming-os/actions/runs/52105972922) |
| 软件与更新 | 从浏览器下载并安装 DEB | [52106139530](https://github.com/bzm2008/ming-os/actions/runs/52106139530) |
| 软件与更新 | 从只读 U 盘安装 | [52105972918](https://github.com/bzm2008/ming-os/actions/runs/52105972918) |
| 软件与更新 | CoCo Music 离线候选 | [52105972843](https://github.com/bzm2008/ming-os/actions/runs/52105972843) |
| 软件与更新 | 若蘅浏览器直播 | [52109065843](https://github.com/bzm2008/ming-os/actions/runs/52109065843) |
| 软件与更新 | 按变更对象传输 | [52106139478](https://github.com/bzm2008/ming-os/actions/runs/52106139478) |
| 软件与更新 | 系统树启动实验 | [52106139491](https://github.com/bzm2008/ming-os/actions/runs/52106139491) |
| 硬件与性能 | WPA2 密码连接 | [52105972983](https://github.com/bzm2008/ming-os/actions/runs/52105972983) |
| 硬件与性能 | 时间、声音与背光 | [52105972828](https://github.com/bzm2008/ming-os/actions/runs/52105972828) |
| 硬件与性能 | 兼容图形启动 | [52106139515](https://github.com/bzm2008/ming-os/actions/runs/52106139515) |
| 硬件与性能 | 五种旧 CPU 配置 | [52106139467](https://github.com/bzm2008/ming-os/actions/runs/52106139467) |
| 硬件与性能 | 两种固件睡眠与唤醒 | [52106139462](https://github.com/bzm2008/ming-os/actions/runs/52106139462) |
| 硬件与性能 | 内核待机 | [52106139545](https://github.com/bzm2008/ming-os/actions/runs/52106139545) |
| 硬件与性能 | 限速磁盘 | [52106139447](https://github.com/bzm2008/ming-os/actions/runs/52106139447) |
| 硬件与性能 | 一小时桌面耐久 | [52105972848](https://github.com/bzm2008/ming-os/actions/runs/52105972848) |

同一份验收包内的 `验收记录/checks.json` 可用于比对每个任务、提交、媒体摘要及原始产物。该文件的 SHA-256 为 `8f345f8ac656343890155df06bfafb275d1fdcc15447688bd259365c1118cad5`。
