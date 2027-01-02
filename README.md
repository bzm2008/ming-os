# 铭 OS 27 · 青岚流光（Ming OS）

**简体中文** | [繁體中文](README.zh-TW.md) | [English](README.en.md)

**让老电脑重新好用，也让 Linux 更适合中文用户。**

铭 OS 是基于 Debian 13（Trixie）的开源桌面操作系统。我们希望即使是一台十几年前的电脑，也能拥有轻快、整洁、美观的桌面，日常操作不必依赖终端。

[官方网站 / 下载](https://ming.sca-hub.cn/) · [最新正式版本与校验信息](https://ming.sca-hub.cn/api/onion-update/iso-release?channel=stable) · [发行与源码](https://github.com/bzm2008/ming-os/releases) · [问题反馈](https://github.com/bzm2008/ming-os/issues)

## 认识铭 OS 27

- **轻量而美观**：自研 Ming 桌面、窗口管理器和设置中心，支持三段式、经典菜单式及一体式 Dock，提供随设备能力调整的动效与透明效果。
- **为中文日常使用设计**：中文界面、拼音输入、图形化设置、驱动诊断、应用商店和文件管理；优先关注国内用户真正需要的软件和官方软件渠道。
- **多盘统一管理**：统一入口浏览和管理存储设备，减少在不同盘符之间来回查找的麻烦；实际文件分配受设备与存储设置约束。
- **系统应用与 AI**：内置铭荼助手、浏览器、文件管理、办公、录屏、截图、音乐等应用。铭荼支持 Scallion 账户授权；第三方服务和应用的可用性以对应版本和授权为准。
- **安全更新**：支持 A/B 双槽更新与回退；OSTree 增量更新用于适用的升级路径。系统更新尽可能保持用户文件、应用状态和设置，首次引导不会因正常升级反复出现。
- **照顾旧设备**：兼顾传统 BIOS 和 UEFI 引导，提供无线网络、声音、显示、打印及其他硬件诊断入口。具体设备仍取决于 Linux 驱动与固件支持。

## 下载与安装

| 项目 | 说明 |
| --- | --- |
| 当前产品系列 | 铭 OS 27 · 青岚流光 |
| 系统基础 | Debian 13 / Trixie |
| 内核 | Linux 6.12 LTS 系列 |
| 正式安装镜像 | amd64（64 位 x86，Intel / AMD） |
| 引导方式 | 传统 BIOS / Legacy 与 UEFI |
| 硬盘空间 | 27.0.2 双槽安装最低 28 GiB；27.0.3 候选已验收 26 GiB（包含标称 28 GB 磁盘）。以官网当前镜像的安装器要求为准，建议预留更多空间用于应用和文件。 |

1. 在 [官方网站](https://ming.sca-hub.cn/) 选择最新正式版。支持 R2 直连及网页种子等下载方式，以官网显示为准。
2. 下载后核对官方提供的 SHA-256，使用 Rufus、Ventoy 等工具制作启动 U 盘。
3. 从 U 盘进入 Live 桌面体验，确认显示、网络和输入设备等，再启动图形化安装器。
4. 选择目标磁盘或受支持的手动分区方式。安装前请备份重要文件，尤其是已有 Windows/Linux 的磁盘。
5. 安装完成后移除 U 盘，重启进入系统，按首次设置向导配置。

正式版号、镜像下载地址、文件大小和 SHA-256 统一以 [稳定发布清单](https://ming.sca-hub.cn/api/onion-update/iso-release?channel=stable) 为准，不在 README 写死历史镜像链接。32 位 x86、ARM64 及其他架构不应使用 amd64 ISO，相关适配另行发布。

## 更新与恢复

已安装用户可在 **设置中心 → 系统更新** 检查并安装官方更新。旧版本可能按照官方兼容路径逐步升级，不必自行跳过中间版本或关闭完整性检查。

27.0.3 的发布候选增加了离线更新包检查、R2 与种子下载的切换/恢复，以及 Scallion 账户找回与故障自动回退等改进；这些功能须在相应正式版本发布后使用。离线更新必须使用官方签名的更新包，并以系统提示为准，不能将任意 ISO 当作可直接覆盖安装的更新。

密码找回需要提前完成设置。升级到支持 Scallion 账户找回的版本后，趁能够正常登录时绑定这台设备，并妥善保存离线恢复码。

## 应用与硬件兼容

应用商店区分官方 Linux 软件包、官方网页入口及需要继续验证的应用。不会将仅有 Windows/macOS 版本的应用宣传为 Linux 原生版本，也不会把第三方音乐平台的网页入口当成已实现的平台内播放。

铭 OS 面向旧电脑，但不同显卡、无线网卡、打印机、触控和指纹设备的支持程度取决于具体型号。可通过设置中心的兼容报告和硬件诊断查看实际状态。发现问题时，建议提供系统版本、设备型号、故障截图和脱敏诊断信息，便于复现。

## 开发与贡献

Ming OS 源码按照 [GPL-3.0](LICENSE) 发布，第三方组件遵循各自许可证。正式镜像在官网分发，GitHub Releases 保留源码与发行材料。

- [开发者手册](docs/MING_OS_DEVELOPER_GUIDE.md)
- [贡献指南](CONTRIBUTING.md) · [安全问题报告](SECURITY.md)
- [27.0.2 正式发行源码及材料](https://github.com/bzm2008/ming-os/releases/tag/ming-os-27.0.2-sources-9bf7a20f919e)
- [27 系桌面和升级技术文档（27.0.2 源码快照）](https://github.com/bzm2008/ming-os/blob/9bf7a20f919e00005965d8754c2124c396be555e/docs/build/ming-27-qinglan.md)
- [27.0.3 候选完整镜像验收](https://github.com/bzm2008/ming-os/actions/runs/53295079072)

请以具体版本对应的源码和构建文档为准。默认分支中的历史构建脚本不一定与 27 系正式镜像一致。提交代码前先运行对应的单元和契约测试，涉及安装、升级或权限的改动需补充真机或虚拟机验收；不得提交密钥、凭据及用户隐私数据。

欢迎在 [Issues](https://github.com/bzm2008/ming-os/issues) 提交可复现的反馈，或通过 Pull Request 参与改进。

---

**Ming OS 27** is a lightweight, Chinese-first desktop Linux distribution built on Debian 13. It focuses on older 64-bit PCs, an approachable native desktop, localized daily-use applications, and reliable system updates. Download the current public release and view release details on the [official website](https://ming.sca-hub.cn/).
