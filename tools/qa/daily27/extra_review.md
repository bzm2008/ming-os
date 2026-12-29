# 新场景官方桌面分发审查（2026-12-29 UTC）

本批选取照片、本地文档处理、教学、桌面效率、组织沟通与合法跨设备协作场景。项目有中文界面资源或面向中文用户的官方渠道，实际国内用户规模未独立测量。使用源审查为后续隔离静态下载及 VM 验收提供输入。

## 结果

- 40 个品牌假设，先与 C04、当时正式版工作树、188 条旧生态结果、12 个星火分类的全部 999 个展示条目、46 条 community 记录、16 个已锁桌面项目、3 个便携应用逐项比对。13 个已有品牌立即排除，27 个未匹配品牌进入进一步核查。参考 `extra_screen.json` 的确切源提交、清单摘要及匹配原因。名称、别名与项目地址筛选仍可能遗漏隐藏别名。
- 11 个项目获得连续两版公开稳定、精确架构或有明确 `all` 架构区别的官方资产及各自发行标签许可文件，共 22 个资产，逐项保留 GitHub release ID、asset ID、tag、文件名、字节数、官方 API SHA-256、正式发布链接。
- 5 个条件性原生 DEB 候选、1 个 AppImage 运行时安全待验候选；另 5 个有完整资产对但存在许可、架构或安全启动阻断。当前只有静态元数据审查，实际完整下载字节、安装、版本升级、运行、面向国内用户的服务可用性及新增达标软件数均为 0。
- 其他 16 个未匹配品牌未获得两版所需证据。ClassIn 例外获得一个高价值国内厂商正式当前 DEB，单列下一步。详细状态见 `extra_candidates.json`。

| 场景 | 当前 → 上一稳定版 | 形式 | 状态 |
|---|---|---|---|
| Ente Photos 家庭照片和相册整理 | v2.0.1 → v2.0.0 | amd64 DEB | 条件候选，官方独立发布仓，源码标签及 AGPL-3.0 逐版核对；相册使用与服务授权待验 |
| nomacs 本地照片浏览 | 3.22.6 → 3.22.5 | x86-64 AppImage | 两版 Qt 简体中文资源与 GPL-3.0；实际包头、运行时、安全启动待验 |
| Mattermost Desktop 组织协作 | v6.4.3 → v6.4.2 | amd64 DEB | Apache-2.0，桌面壳中文资源；需组织授权或隔离合成环境 |
| Rocket.Chat Desktop 组织协作 | 4.20.0 → 4.19.5 | amd64 DEB | MIT，桌面壳中文资源；服务端另验 |
| Zulip Desktop 小组主题讨论 | v5.14.3 → v5.14.2 | amd64 DEB | Apache-2.0，桌面壳中文资源；服务端另验 |
| Delta Chat 合法通讯 | v2.73.1 → v2.73.0 | amd64 DEB | GPL-3.0，桌面壳中文资源；隔离合成会话 |
| Stirling PDF Desktop 本地 PDF 工具 | v3.6.3 → v3.6.2 | x86-64 DEB | 官方 Tauri 桌面端；open-core 多层许可待审，优先只测明确 Local Only 和合成 PDF |
| Bitwarden OSS 分发 | desktop-v2026.11.2 → desktop-v2026.11.1 | amd64 DEB | 仅官方 `oss-` 资产；GPLv3/Bitwarden License 混合许可范围待审。本审查限发行资料和许可，不研究密码、密钥或账户 |
| Kando 桌面快捷菜单 | v3.0.1 → v3.0.0 | amd64 DEB | 源码 MIT，素材和配置依 REUSE 可有各自许可；完整包清单待审 |
| Ulauncher 启动器与本地搜索 | 5.16.3 → 5.16.2 | 架构 all 的 DEB | 当前及历史 LICENSE 明文 GPLv3 或更新版，但 API NOASSERTION、未声明 amd64，实际依赖/架构待审 |
| Stretchly 办公休息提醒 | v1.23.0 → v1.22.1 | amd64 DEB | BSD-2-Clause、两版中文资源。README 提及部分 Linux 上放宽 AppArmor userns 策略；仅在系统安全设置与沙盒保持时正常启动才可继续 |

每个中文资源结论绑定实际两个标签及源文件路径；实际二进制界面未启动验证。Ente Photos 的桌面已发布资产在 [独立正式发行仓](https://github.com/ente/photos-desktop/releases)，与 [源码仓的发布流程](https://github.com/ente/ente/blob/main/.github/docs/app-release.md) 所述一致，两个 `photos-desktop-v*` 源码标签的根 LICENSE 及简体中文资源也分别核对。不得以同组织的其他产品资产替代 Photos。

## 国内厂商当前实证

- **ClassIn**（北京翼鸥教育）：中英文官方下载页均读取正式发布配置。Linux x86-64 的现行 `6.0.11.2387`，官方 HTTPS 物件 `classin_6.0.11.2387_amd64.deb`，490,006,784 bytes；HEAD 200、16 字节 Range 206 及 Debian ar 文件前缀已读回。完整二进制尚未下载、无厂商 SHA-256，未建立前一正式 x86-64 版本。中文通用页面的 6.0.9.94 与 ARM64 的 6.0.11.2388 不能用作旧 x86-64 版本。保留真实选择器、配置键、官方下载地址、协议与说明。按用户主流场景优先安排官方安装链审查，若需要在线账户或接受协议由用户按真实流程决定。当前只有一个无独立 SHA-256 的物件，不进入连续升级批次。
- **华为 WeLink / 华为云会议**：公开官方桌面渠道尚未建立当前 Linux 桌面物件。会议产品官方公告北京时间 2026-12-30 起停止面向新用户销售；Web 入口不计桌面软件。两品牌在本次按同服务调查项保存，未计任何安装。
- **360 安全云盘**：官方论坛旧 Linux 测试公告未建立当前正式、固定、连贯版本的公开信任链。未访问历史分享资源或使用提取码。现行官网下载及连续两个 Linux 物件证据仍缺失。

官方来源与结构化缺口保存于 `extra_vendor_review.json`。没有使用第三方镜像或生成临时下载签名。

## 复查与后续

先重新筛选，再读取发行元数据（只用 GitHub 公共 REST 接口元数据与公开源许可文件，脚本不下载软件本体）：

```sh
python3 -IB tools/qa/daily27/extra_discover.py screen \
  --live-repo ../ming-27-release \
  --prior-catalog-review ../release27/catalog-20h56.json
python3 -IB tools/qa/daily27/extra_discover.py discover
```

选择性重读不完整记录可使用 `discover --retry-existing --select <app-id>`；如已有两版及许可，复用精确静态回执。更改品牌身份、别名、仓库必须先重新筛查，发行正则与中文证据不改变品牌去重范围。

后续 CI 以正式公开稳定 URL 和独立发行摘要核验完整字节、Debian 头/控制信息及维护脚本、AppImage 格式/运行边界、第三方许可和依赖，再在隔离 VM 安装/启动/更新/卸载。程序默认权限、沙盒、AppArmor 或系统安全配置不得降低。需要登录的功能只在适用的合法隔离环境验证，真实个人账号、照片、密码、密钥、课堂、组织资料与外部服务均不触碰。固定资产和许可信息仅用于官方渠道审查，不宣称有再分发权。
