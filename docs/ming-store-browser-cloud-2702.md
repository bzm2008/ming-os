# 浏览器、网盘与远程桌面：27.0.2 候选核验

此增量以 `8b468d81` 为比较基线，其中已经有夸克/QQ/UC 浏览器、夸克/UC 网盘、微云、360、115 等既有工作。仅从该基线取本领域增量，不能以此分支整体替换其他 27.0.2 候选。未修改正式 27.0.1 软件、镜像或站点，未刊载或再分发任何第三方 DEB。

## 用户能发现的入口

| 条目 | 2027-01-01 实际核验 | 目录区分 |
|---|---|---|
| 中国移动云盘 | [运营商产品说明](https://yun.139.com/intro/)；[网页版](https://yun.139.com/w/) 公开 HTTPS 200，实际 SPA 入口；主域会重定向到此路径。 | 新增 **官方网页版**；支持中国移动云盘、移动云盘、和彩云、移动彩云、139云盘及拼音；不建立软件包身份，不装、不更新。 |
| 123云盘 | [厂商首页](https://www.123pan.com/) 所列个人网页登录入口为 [yun.123pan.cn](https://yun.123pan.cn/)，后者匿名 HTTPS 200，实际标题为 123 云盘并加载第一方 Web 客户端。 | 新增 **官方网页版**；支持 123网盘、一二三云盘、全角数字及拼音；不建立软件包身份，不装、不更新。 |
| 115生活 | [厂商 37.3.3 公告](https://115.com/115/T988755.html) 实际提供 x86-64 DEB，而不是普通网页版入口。见下方启动安全门。 | 已有条目仍是 **厂商 Linux 安装包 · 待验证**；将泛化文案换成已发现的应用入口及文件关联问题。 |
| 百度网盘 | [官方下载页](https://pan.baidu.com/download) 可访问，[精确包历史测试](https://github.com/bzm2008/ming-os/actions/runs/52689749884) 超时，本轮同一选择器可返回 302 给厂商 CDN（不保留临时链接），仍未接收完整包，未静审或运行。 | 不变，**官方来源 · 本地选择 DEB**；这不是已验证可安装或更新的承诺，商店不代替用户下载。 |
| 360安全浏览器 | [厂商 Linux 页](https://browser.360.cn/se/linux/) 公开的信创开发者预览有试用与非商用条件；不能据此称已验证通用版。 | 已有条目 **厂商安装方式 · 待验证**；不接公测或企业试用安装。 |
| CrossDesk | [项目官网](https://www.crossdesk.cn/) 和 [v1.7.14-1 官方发布](https://github.com/kunkundi/crossdesk/releases/tag/v1.7.14-1-20261228)，标准 amd64 DEB 原始字节 25,425,612、SHA256 `8aa1ef4078267e4dfe9da4e4a4754ccf5473ffdfd276102b5121204767198c59`；静态读到 Debian 包版本 `1.7.14-1-20261228`，升级与卸载脚本会迁移/调整用户启动配置和 systemd 项，官方指南说明默认监听各接口。 | 已有“仅官网”精确为 **厂商 Linux 安装包 · 待验证**；无商店安装，从未执行脚本、运行程序、测试远控、访问服务器或改变用户电脑。 |
| ToDesk、贝锐向日葵、网易UU远程 | [ToDesk Linux 下载](https://www.todesk.com/linux.html?v=5)、[向日葵下载](https://sunlogin.oray.com/download/)、[网易UU官网](https://uuyc.163.com/)。已有审计指出未有独立发布身份或有后台服务、差异化依赖、卸载读写其他用户的风险。本轮 ToDesk 固定 DEB 地址的 HEAD 一次返回 200 但 MIME 是小体积 HTML，不能以此判定获得有效安装包。 | 原有安全门不放宽；只有官网入口。 |
| QQ浏览器、夸克浏览器、UC浏览器、迅雷 | 原有厂商首页。未找到适合本发行版且准许此方式安装的通用 Linux 安装版本。 | 原分类不变，不回填未经许可的第三方包。 |
| 天翼云盘、阿里云盘、夸克网盘、UC网盘、腾讯微云、坚果云 | 原渠道保持；[阿里官方 Linux 第三方应用目录](https://www.alipan.com/download/externalApplications) 不等于阿里原生 DEB；[坚果云 Linux 官方说明](https://www.jianguoyun.com/s/downloads/linux) 是 Nautilus 插件与同步软件，Thunar/Dolphin 插件状态不能从 Nautilus 版本推断。 | 原有网页、本地 DEB 或暂缓分类保持；未登录、未同步。 |

真实 Store 提供者以 `8b468d81` 的 82 项为基础变为 **84 个厂商条目**：13 个原有直装配置、12 个原有本地 DEB、30 个网站、29 个暂缓（20 个网页形式、9 个目录形式）。两项新增均是网页，**新增原生直装数为零**，不是兼容性测试计数。另将 CrossDesk 从旧的网站分类精确为暂缓，没有增加安装入口。每个条目 URL 与已允许程序 ID 绑定；谎报包、修改站点参数、附加下载或替换成安装模式仍被拒绝。

## 已有安全证据及明确未完成处

- **115生活**：[静态包审查](https://github.com/bzm2008/ming-os/actions/runs/52579111441) 真正匹配 37.3.3 83,554,944 B、项目记录 SHA256 `15f2aa665ac3e45ba530cdee71f0a83b1e06b982d84b0e45f0cf79278555b158`（不是厂商签名）。[隔离证明](https://github.com/bzm2008/ming-os/actions/runs/52708721149) 使用的是旧 27.0.0 集成镜像：37.3.2 本地 DEB 安装及第一次离线窗口可见；进入系统读回后发现用户目录出现同名桌面项、5项 MIME 变化中 4 项不符合预设范围，关闭窗口后 1 个进程尚在。原失败不放宽，不视为完成 37.3.3 运行、升级、卸载或账号验证。
- **OpenList Desktop**：[0.9.1 项目发布](https://github.com/OpenListTeam/OpenList-Desktop/releases/tag/v0.9.1)，GPL-3.0 源码；精确 DEB 52,863,000 B、SHA256 `d9591b8c2970a8ad5c2ae1d50873545b260ccba1ac47fbc5ad1972d038242534` 据 GitHub 官方发布元数据并回读确认，不是独立发布者签名。包无 maintainer scripts，依赖 OpenSSL、Ayatana GTK 指示器、WebKitGTK 4.1、GTK 3，推荐 rclone（本实验不安装、不挂载）；默认 OpenList Core 自动启动关闭。原 [旧 ISO 实验](https://github.com/bzm2008/ming-os/actions/runs/52531959289) 在缺少待预取依赖时停止、没有发生安装；[本轮隔离 Debian 13 实测](https://github.com/bzm2008/ming-os/actions/runs/53096018984) 的签名仓预置依赖实际为 OpenSSL 3.5.10-1~deb13u1、Ayatana 0.5.94-1、WebKitGTK 2.54.5-1~deb13u1、GTK 3.24.49-3。断网环境真实 APT 安装及卸载，只增删目标包，应用和桌面入口的 SHA 一致，系统源/服务状态和合成文档保持，无新增监听。实际普通用户经原始桌面入口启动进程；CA 缺失的实验容器中两个网络初始化线程报错，可见窗口与 WebKit 限制没有达到判定条件，不能等同运行实测通过，也不能据此断定正式系统启动失败。已独立核证 GitHub 报告 18384281676 的 ZIP SHA256 为 `9b777ddb9e2785bae1603c1a19d2cd8bb14273de1c010767f815f789a5987e2a`。冻结 27.0.1 的正式库存证明确有 `ca-certificates 20250419+deb13u1`，没有列出 WebKitGTK 4.1 和 Ayatana 指示器这两项直接依赖。一次[有界复验](https://github.com/bzm2008/ming-os/actions/runs/53096322980)在同样断网实验环境补上正式版的 CA 包：无先前 CA 错误，安装、卸载、两个产品文件、无新监听、系统服务配置和合成文档保留均重新核验。普通用户经原入口启动，与其同 PID 的 X11 可见窗已找到，首个几何断言未通过；厂商[原始配置](https://github.com/OpenListTeam/OpenList-Desktop/blob/v0.9.1/src-tauri/tauri.conf.json)的 1200×800 被本次几何正则排除，未记录窗口实际尺寸，不能解释为产品失败。没有 WebKit 子进程隔离证据；不能断定实际可用，也未完成正式启动链。报告 18384237075 ZIP SHA256 `1d7436fc78c79f9b78d44473df87e8a589dec793718f442a73f81b7fc2906f9f`。保留商店暂缓，不改正式版；不继续重复试验。
- **Motrix**：确有 [27.0.0 历史 2.7.1→2.7.2 商店升级、重新打开、卸载完整证明](https://github.com/bzm2008/ming-os/actions/runs/52712638149)，未测试真实下载任务。当期上游 [2.7.3 发布](https://github.com/agalwood/Motrix/releases/tag/v2.7.3) amd64 DEB 113,032,484 B、GitHub 元数据 SHA256 `076b206b40f8a506292c7e5f9ae03c8c4435e248e4d29175a144f3e0c037430a`。不能把过去 2.7.2 的验收套到新版本；本轮未扩大版本范围。
- **原生替代工具**：Debian 签名仓已有 [Remmina](https://packages.debian.org/trixie/amd64/remmina)、[qBittorrent](https://packages.debian.org/trixie/amd64/qbittorrent)、FileZilla 等条目。不重复建设，也不把这些条目报作新增国产应用。远程连接和 BT 任务不在本轮测试范围。

后续优先候选：[蓝奏云](https://www.lanzou.com/) 的官网可引导至独立官方网页账号入口；[联通云盘隐私政策](https://panservice.mail.wo.cn/web/protocol/cloud/panapp_privacy_20220221_Android.html) 指定 pan.wo.cn 为网页端，但本机未稳定访问该入口；[Seafile](https://www.seafile.com/download/) 有 [Debian 13 签名仓图形客户端](https://packages.debian.org/stable/net/seafile-gui)，已有[签名仓 AppStream 核验产物](https://github.com/bzm2008/ming-os/actions/runs/52511306926)显示包含 `seafile-gui`（非完整 Linux 客户端生命周期实测），不会创建重复厂商条目。本轮不把这些算成新增。

安全门之外仍需用户对厂商条款有权授权；本轮只核公共页面及固定软件包、在不连网络的测试环境验收，不登录真实账号、不上传文件、不连接外部远程桌面、不部署任何服务。

## 商店入口验收

[53095806717 的 catalog 作业](https://github.com/bzm2008/ming-os/actions/runs/53095806717/job/164417401954) 全部通过，测试源码提交 `96ab4f5d501db9255a0cd40c1a48282bdccf722c` 与本支最终的目录、提供者及验收测试文件逐字相同：102 项 Linux 测试，以及真实 Debian 13 GTK 原生商店四种布局（1366×768 100%、1920×1080 200%，各测正常及高对比）。每种布局有 43 个搜索、21 个详情动作读回；两项新入口的官方 URL 经真实点击精确交给浏览器启动边界，外部浏览器和网站会话没有在这次离线 GTK 实验中启动。两条详情均可见「官方网页版」，没有安装、更新、卸载或本地 DEB 控件。网站匿名可达由单独的 HTTPS 请求验证。

核验产物 18383463943、12,770,684 B，ZIP SHA256 `35d050db0f79bfdff093fc731427043c7184e6aedc2574fa2536881cc46dd4fd`，验证了 ZIP CRC、提交身份、四份场景结果及两份倍率汇总。该旧组合 workflow 的独立 OpenList job 不通过，不能把整组运行标作全绿；OpenList 已移到单独 QA 工作流。
