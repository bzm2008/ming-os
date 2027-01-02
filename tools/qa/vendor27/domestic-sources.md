# 国产软件源核对记录

2026-12-27，Ming OS 27 第三轮，范围为 amd64。仅核对公开的厂商入口、软件包控制信息和 Debian 仓库条目。测试所用安装包均在临时环境获取，不随镜像分发。其他架构、厂商账号、同步、聊天、入会和音视频硬件能力均需另测。

## 官方 DEB 直装

微信、QQ、腾讯会议的确切包版本、受信路径、入口和验收步骤见[三款官方 DEB 验证说明](README.md)。仅通过各自官网的 HTTPS 分发流程取得，商店依据系统目录中的 SHA256 与包内身份完成独立核对。QQ 必须使用厂商当次签发的官方地址。微信网址内容变化时等待新版本核对，不能动态接受更新的哈希。三者均未以厂商公钥验证包签名。

[首轮会话检查](https://github.com/bzm2008/ming-os/actions/runs/52117626218)中，微信和腾讯会议在 Debian 13 隔离 X11 桌面分别出现两次稳定窗口，正常退出、重开及卸载通过。QQ 在该容器中未见可用窗口。[首轮独立 QQ 虚拟机](https://github.com/bzm2008/ming-os/actions/runs/52118763014)可以启动、退出、重开和卸载，首次检测没有确认渲染进程的隔离状态。[补充复测](https://github.com/bzm2008/ming-os/actions/runs/52119556695)保留了原有的渲染进程限制要求，并兼容 Electron 的两种进程参数布局。以上均不证明精确 Ming OS 镜像上的图形授权与账户服务可用。

## 使用 Debian 13 软件源直接安装

| 软件 | 官方包清单与启动入口 | 额外检查 |
| --- | --- | --- |
| 深度影院 | [deepin-movie.desktop](https://packages.debian.org/trixie/amd64/deepin-movie/filelist) | 以合成音视频测试离线播放、字幕和退出 |
| 深度录屏 | [deepin-screen-recorder.desktop](https://packages.debian.org/trixie/amd64/deepin-screen-recorder/filelist) | 仅捕获测试桌面，验证录屏权限、保存和回放 |
| 深度相册 | [deepin-album.desktop](https://packages.debian.org/trixie/amd64/deepin-album/filelist) | 用临时图片验证导入、搜索、再打开 |
| 深度计算器 | [deepin-calculator.desktop](https://packages.debian.org/trixie/amd64/deepin-calculator/filelist) | 基础运算、科学计算、键盘操作 |

以上四款加入现有 APT 目录，复用受签名索引保护的系统软件源。实际按钮状态依赖本机当前候选版本和依赖求解。尚未进行这四款的运行验收。低配机器先检查新增桌面组件和磁盘占用，不预装第二套桌面。

## 官网获取与本地 DEB 候选

| 软件 | 已核对内容 | 处理方式 |
| --- | --- | --- |
| [WPS Office](https://linux.wps.cn/) | 官网列出 x64 DEB，文件名含 12.1.2.30327，下载按钮会生成有时效的链接 | 由用户在官网完成厂商流程。确认许可、包名、构建版本和可用的常规分发方式后，才评估直装 |
| [网易有道词典](https://fanyi.youdao.com/download-multi/) | 官网 Ubuntu amd64 DEB 的控制包为 `youdao-dict` 6.0.0，依赖 PyQt5 QtWebKit、Tesseract、多个语言包和多媒体组件 | 新增本地 DEB 入口。先用完整 Debian 13 索引模拟安装，不能混入 Ubuntu 软件源或替换系统库 |
| [坚果云](https://www.jianguoyun.com/s/downloads/linux) | 官网 Debian amd64 包控制信息为 `nautilus-nutstore-public` 6.4.3。此包用于 Nautilus 集成，依赖 `libnautilus-extension1a` 等组件 | 新增厂商入口并提示桌面环境要求。不把安装扩展当作可用同步服务，不自动下载或执行二次安装脚本 |
| [飞书](https://www.feishu.cn/download) | 官网说明支持 Linux，当前核查时未稳定取得具体 DEB 信息 | 保留官网获取，待复核版本、架构、许可和校验方式 |
| [百度网盘](https://pan.baidu.com/download) | 下载入口可访问，当前未确认真实 Linux DEB | 仅保留官网获取，不推断网盘登录和读写 |
| [钉钉](https://www.dingtalk.com/) | 本次获取下载资料时 TLS 连接中断 | 保留已有入口，待官方页面可用时复核，不关闭证书检查 |

候选升级为直装前，必须核对实际下载流程、明确安装授权、完整包内容、主程序与桌面文件归属，以及安装、启动、正常退出、重开、卸载和失败恢复。不得将第三方重新打包视作官方 DEB。

## 公开分发前的品牌与许可核对

本表记录当前集成方式与待核对事项。厂商官网可下载、项目验证过 SHA256、软件可运行，这些证据均不能单独证明获得了重分发、商标使用或联合推广许可。

| 项目 | 当前边界与应保留的证据 |
| --- | --- |
| Chromium、Google Chrome 与 Electron | [浏览器对比](../browser27/README.md)单独使用 Debian Chromium。系统中还存在 [Electron 45.4.1](https://github.com/electron/electron/blob/v45.4.1/LICENSE) 内嵌的 Chromium。按[现有构建检查](../../iso27-apps/verify)保留实际运行时的 LICENSE、LICENSES.chromium.html 与适用的第三方通知，逐项核对版本及源码义务。[Chromium 许可证](https://chromium.googlesource.com/chromium/src/+/main/LICENSE)和[官方品牌构建说明](https://chromium.googlesource.com/chromium/src/+/main/docs/google_chrome_branded_builds.md)区分了开源代码与 Chrome 专有标识。商店里的 Chrome 仅保留厂商官网入口，产品界面不借用 Chrome 标志或宣称 Google 背书，参见 [Google 品牌规则](https://about.google/brand-resource-center/guidance/)。 |
| 若蘅与 Firefox ESR | [若蘅集成说明](../../../apps/ming-browser/README.md)使用 Debian Firefox ESR、系统扩展和企业策略。公开发布前，对照实际包、搜索及主页设置、预装扩展和用户可见品牌，保存适用条款或授权依据。[Mozilla 分发政策](https://www.mozilla.org/en-US/foundation/trademarks/distribution-policy/)明确列举扩展和默认设置，[Debian 与 Mozilla 的历史说明](https://bugs.debian.org/cgi-bin/bugreport.cgi?bug=815006)对特定类别的 Debian 衍生版补丁另有说明。当前组合能否适用仍待核实。不能把 [MPL 2.0](https://www.mozilla.org/en-US/MPL/2.0/) 或 Debian 包的可安装性当成这一组合已取得[商标许可](https://www.mozilla.org/en-US/foundation/trademarks/policy/)的证据。 |
| Ming Store 与兼容助手 | 首次安装前显示实际厂商和核验方式，首次使用协议交由用户本人处理。第三方名称仅用于准确识别产品和描述兼容范围。未安装时使用通用功能图形，安装后从真实系统桌面入口读取应用图标。上线宣传及截图另核实许可，避免宣称品牌授权、认证或合作。参见 [Microsoft 商标要求](https://www.microsoft.com/en-us/legal/intellectualproperty/trademarks)与 [Debian 商标政策](https://www.debian.org/trademark)。 |
| 听岚与 Papyrus | 听岚的上游版权、修改日期、对应源码与运行时义务见[随附声明](../../../apps/ming-music/ming/NOTICE)，工作名仍需商标核对。办公引擎、插件和文档格式的许可与品牌边界沿用[办公验收说明](../papyrus27/README.md)，分别核对实际随镜像分发的版本。 |
