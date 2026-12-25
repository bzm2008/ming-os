# Ming Desktop 27 · 设计与实机验收

本目录对应 27.0.0 开发线。冻结基准是用户批准的 15 张 2160 × 1350 PNG，设计坐标为 1440 × 900。原始图片在 Ming-OS-27-Designs.zip 中，单独保留；提交只记录文件名、内容 SHA-256、模块归属和必要的应用资源。使用以下命令确认已解压的基准。

```sh
python3 tools/qa/design27.py /path/to/reference-directory
```

## 运行范围

- `desktop/` 是新的原生桌面。入口 `desktop/integration/ming-session.desktop` 使用 ming-session，负责启动 ming-wm 与 ming-shell。设置和商店 GUI 按需启动。通知由同一 Shell 进程提供。
- `tools/qa/stage-desktop27.sh` 将九个组件、会话入口和应用装入全新的临时目录。CI 只在一次性 Debian 13 容器里运行这些文件。套件没有提供磁盘安装、提权安装、无线设备和正式签名功能，不能作为 ISO 发布。
- `.github/workflows/ming-27-desktop.yml` 以普通测试用户运行 Xvfb、D-Bus、会话启动与 GTK 操作，收集窗口树、截图和原生测试报告。无线扫描和安装授权用测试替身，包由 dpkg-deb 真实构建。不得将截图或单测当成真实入网、授权或硬盘启动证据。
- `tools/qa/audit-desktop27.py --format json` 输出旧依赖线索。使用 `--rootfs /path/to/unpacked-image` 核对目标镜像内已安装软件包及会话。源码中有引用不代表镜像安装了软件；没有指定 rootfs 不能推断已移除。
- 旧 `build_onion_os.sh` 仍生成 26.4.5 系列，暂不从这条路径发布 27。新版必须在 Live、硬盘、升级用户三个环境中分别确认无 Xfce。设计版本、开发构建版本和正式发布版本分开管理。

## 设计对应关系与下一验收项

| 基准 | 当前入口 | 下一项必须核实的体验 |
| --- | --- | --- |
| desktop | shell/desktop.py | 壁纸构图、快捷方式目标、天气可用性和小屏文字 |
| dock | shell/taskbar27.py | 三段独立表面、控制中心、最大化避让与全屏前后恢复 |
| start | shell/launcher.py | 应用网格、搜索、最近文件、账户和电源 |
| tasks | wm/cycle.c、shell | 真实窗口预览、关闭、焦点和 Alt+Tab |
| power | shell/panel.py、session | 取消不丢工作、拒绝可恢复、真机断电 |
| files | assets/ming-files.py | 内置统一目录与容量，外接卷独立，缺盘和同名保护 |
| store | assets/ming-store.py | 两栏推荐列表、真实软件源、安装和卸载回读 |
| settings | assets/ming-settings.py | 加密热点输入、取消、失败重试、真网重连 |
| login | greeter | 真实 greetd、登录、错误提示与切换用户 |
| lock | lock | 锁定后无法操作桌面，正确认证才解锁 |
| installer | Calamares 集成待迁移 | UEFI、传统 BIOS、保留双系统的分区与启动证据 |
| update | updated 与设置 | 实际签名发现、暂存、启动、回退与文件摘要 |
| feedback | 诊断与 Scallion | 先预览再确认、离线保存、服务端复检、取消零上传 |
| package | assets/ming-store.py | 真实 DEB 审阅、授权、版本回读、启动、卸载 |
| welcome | oobe | 可离线、可跳过、完成后重登不重复 |

## 验收方式

每一项分别保存源码提交、版本、分辨率、字体、截图、用户步骤和结果。设计对照时优先核对窗口比例、主要控件坐标、中文清晰度、焦点、颜色和可读性。动态日期、网络、电池和可用应用使用真实值，不能为了截图伪造硬件。缺少依赖的应用不能显示可用。黑屏、空白、占位页面和回退到经典布局都不能计入新桌面通过。

在 1440×900 检查基准布局，在 1024×768 和 1366×768 检查不遮挡与可操作性。复测 4 GiB 整机，分别记录会话就绪、启动应用、挂起恢复和异常关机。仅当 26.4.5 试升、旧槽回滚、数据完整性和真实设备验收通过后，才评估正式发布。
