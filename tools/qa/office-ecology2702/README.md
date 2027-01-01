# 27.0.2 办公与协作目录候选，2027-01-01

基线为正式 27.0.1 的源码 `5669ed59e2f33d0004cc076e3dfb1892e824be9c`；这是独立候选，并不是正式发布承诺。没有重新托管厂商软件、导入新仓库或密钥，也未新增自动安装许可。

| 搜索条目 | 在商店中的处理 | 官方依据 |
|---|---|---|
| 石墨文档 | 既有精选占位变为官方网页版 | [实际入口](https://shimo.im/welcome) · [厂商客户端说明](https://shimo.im/help/articles/AWJI3M7WABTK6.html) |
| 钉钉文档 | 既有精选占位变为官方网页版；与钉钉客户端分开 | [厂商文档入口](https://docs.dingtalk.com/) |
| 金山文档 | 新增官方网页版；“金山文档”精确搜索优先于 WPS 桌面程序 | [厂商入口](https://www.kdocs.cn/welcome) |
| 飞书文档 | 新增官方网页版，与飞书桌面包分别呈现 | [官方入口](https://docs.feishu.cn/) |
| 语雀 | 新增官方网页版；不把现有 Win/Mac 客户端当作 Linux 原生版 | [官方入口](https://www.yuque.com/) · [官方客户端下载页](https://www.yuque.com/download) |
| 有道云笔记 | 原条目改为实际官方网页版；**不是**解除原生版的沙盒限制 | [网页版](https://note.youdao.com/web/) · [官方下载页](https://note.youdao.com/download.html) |
| 石墨 Office | 新增官网下载页，仍显式“待验证”；和石墨文档 SaaS 是不同产品 | [正式客户端下载页](https://shimooffice.com/download/) · [许可](https://shimooffice.com/agreements/user/) · [品牌关系](https://shimo.im/blog/articles/BDXU6SOEACEO6.html) |

相对冻结基线：六个厂商目录新行（五个网页＋一个待验证原生包）、一个原有网页替代渠道；其中两行原本已在精选中以无来源文字占位展示。**新增原生直装数为 0。** 只核验公开网页和商店转交 URL，不声称验证登录、文档内容、联机协作、账户隐私或全部浏览器适配。钉钉文档进入官方带登录的产品页，不捏造团队空间地址。

## 原生证据与边界

- 石墨 Office 官网来自厂商石墨文档官网的明确链接，其公共 Linux x64 下载在 2026-12-31 发布。HTTP Range 206 及 Debian 控制归档读回为 `shimo-office 1.0.0-844 amd64`，400,387,544 字节、解包估计 1,300,809 KiB，网页公布 SHA256 `0962e951814ab881dd4dece4a9483e53ccd79a434848da44d8a047095a11aacb`。官网也提供 ARM64 和 UOS 等专版，但未对它们验包或宣称兼容。**实际安装或使用即同意**厂商协议，个人基础版仅本人终端的非商业用途、企业或组织须书面授权。仅校验公开包不安装、不启动、不更改或重新分发。不接受厂商条款，不声称正式支持。CI 静态校验对整件字节哈希，不保存包。
- 腾讯会议 `wemeet 3.26.10.401 amd64` 官方固定地址在本轮返回 HTTP 206、197,268,516 字节和同版本/架构；目录本来已经提供精确项目 SHA256 的厂商直装，本轮不是新增。旧 [52530115368](https://github.com/bzm2008/ming-os/actions/runs/52530115368) 27.0.0 候选报告（artifact 18148527330，ZIP SHA256 `ddc0a908fad9f21d59e2910fe623b20c39a622acdd8604b8246e48a1bb9693d6`）证明真实 GTK 搜索、Polkit 授权、仅允许官方 CDN 下载、离线两次首窗并退出、卸载、系统事务及权限页。普通 DEB 不声称摄像头/麦克风受系统权限中心拦截；未入会、登录或验证设备。单独 CI 对精确原始 27.0.1 ISO 重跑，不修改产品或限制。
- WorkBuddy 和飞书：冻结 JSON 的原始保底行分别写 hold/本地包；实际运行时 `APPROVED_BRAND_DEBS` 已覆盖且只放行确切 WorkBuddy 5.11.8、飞书测试版 8.4.23-0 两个哈希；不是所有新包可直装。[52979914915](https://github.com/bzm2008/ming-os/actions/runs/52979914915) 与 [52999017665](https://github.com/bzm2008/ming-os/actions/runs/52999017665) 只证明各指定包的离线、本地 DEB 安装、首窗、重开、卸载和托盘退出。飞书观测到两个已过滤渲染器；WorkBuddy 渲染隔离未证实。未验证真实登录、会议/AI、在线商店下载、跨版更新或全部包能力，本分支不修改原准入规则。
- WPS 官网当前正式 Linux x64 仍是 12.1.2.30327，原有浏览器子进程隔离风险门槛保持；不再启动已知版本。钉钉官网声明有 Ubuntu/Debian 版，原固定 9.0.0.261201001 CDN 本次 Range 返回 403，当前选择器未能稳定连接；不据此声称厂商已撤下源。原安装高权限辅助程序及沙盒参数问题未解除。只保持原有用户自行提供 DEB 的审查入口。
- 有道云笔记最新官方 Linux 路径本次读取到 `ynote-desktop 8.2.100-14185 amd64`，202,601,094 字节，未确认新的可解除原启动入口沙盒暂停版本。不再启动已暂停版本；以官方网页提供实际替代路线。企业微信仍只提供官网，未确认普通账号的通用 Linux 桌面包，不用政务/专有渠道冒充。
- 思源原厂当前 3.9.1 仍是此前受限版本；小段原包已读回 `siyuan 3.9.1 amd64`、237,902,120 字节；[前次静态来源核对](https://github.com/bzm2008/ming-os/actions/runs/52557516413) 不代表必要渲染隔离通过。不改包、不改系统沙盒、未运行该包。

## Final exact-commit evidence

- Catalog code `2c4bc550ccfd8d1718b7dcc364e64db403aa1774`. [CI 53095599248](https://github.com/bzm2008/ming-os/actions/runs/53095599248) passed both jobs. GTK artifact 18384490642 (ZIP SHA256 `63c9c843d195ed8748d553285edde6917416f7267e891503644e5e4957a17618`) proves six searches and seven real details/action handoffs each at 1366×768 / 100% and 1920×1080 / 200%, with zero attempted network/package transactions. Shimo artifact 18383707541 (ZIP SHA256 `718b53ae7c14f68f22ecd5ae594ea6b389dbfe2b57a7bf685ce2b4dfb88fa4b7`) independently proves the complete stream matched the publisher's SHA256. Both artifact digests and ZIP integrity were read back. No binary preserved, no EULA accepted, package not installed or launched.
- Tencent Meeting [first run 53095243471](https://github.com/bzm2008/ming-os/actions/runs/53095243471) stopped before an application transaction at the old fixture's installed component check. Its original 684-byte report ZIP SHA256 is `5efdb04f8a189b1a33eae9aad89e8da2e918d9e540616163c216774326e862d1`. The old fixture's unbound predecessor home was corrected in isolation.
- Tencent Meeting [second run 53095867439](https://github.com/bzm2008/ming-os/actions/runs/53095867439), `eb02c4ffd01710285ab869996559b8a3b7cdf786`, was cancelled when the [publisher agreement](https://rule.tencent.com/rule/preview/ab9ea528-0bf1-47b3-a8c3-f001b98912e2) was reviewed and §19.1 made treatment of pre-service launch uncertain. By then the preserved partial report had already observed the original GTK search, local Polkit authorization, pinned vendor installation, network-off, one first window and its close. No vendor agreement button was clicked, no real account, no service use. Reopening, uninstalling, final root journal/permission evidence and full 27.0.1 lifecycle were **not** verified. Artifact 18383189552, ZIP SHA256 `3b615588616164f58ccae61e001171176f2faf66766830385d528e8acaa3a1ee`, contains only the partial report and Store review. Do not relaunch vendor runtime verification without resolving this scope.
