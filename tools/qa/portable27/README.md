# 三款个人 AppImage 的双版本静态审查

本目录只供隔离核验。它不向商店白名单写入项目，不签发或转存安装包。每个应用保留两条准确的 GitHub 发布记录。请求只能选择应用，不能传入下载地址、版本、命令或凭据。

## 已核对的来源

2026-12-29 16:29–16:31 UTC，在本机使用匿名 HTTPS 复核。先用官方 Git 远端的标签引用和解引用结果锁定源码，再按提交获取许可证正文并核对长度和 SHA256。随后复查 GitHub API 的引用、许可证、发布编号、资产编号、名称、长度与发布摘要。Saber 的标签对象和对应提交分别记录。首次匿名 API 检查遇到限额，额度恢复后重查。海文和 VNote 旧版首次元数据读取出现 TLS 断连，独立复查通过。

下表为**响应头**记录。六次匿名资产 HEAD 请求均从 api.github.com 收到 302，在指定的 release-assets.githubusercontent.com 资源路径收到 200 和相符的 Content-Length。没有在本机获取二进制正文，未实证 GET 或包体 SHA256。完整发布与许可锁定值见 [pins.json](pins.json)。

| 应用和发布 | 固定提交上的源码许可 | 响应长度（字节） |
| --- | --- | ---: |
| [Saber 1.37.2](https://github.com/saber-notes/saber/releases/tag/v1.37.2) | [GPL-3.0](https://github.com/saber-notes/saber/blob/9b2a3b22c314f5b3487c4c43a2b3de0621809e20/LICENSE.md) | 97,352,184 |
| [Saber 1.38.0](https://github.com/saber-notes/saber/releases/tag/v1.38.0) | [GPL-3.0](https://github.com/saber-notes/saber/blob/a817561306e4ffefbf025fc521a77ce5c1d1e5b3/LICENSE.md) | 34,413,048 |
| [VNote 4.21.0](https://github.com/vnotex/vnote/releases/tag/v4.21.0) | [LGPL-3.0](https://github.com/vnotex/vnote/blob/3bd81ff7c97171f1414df25737b2d9a99ddaec11/COPYING.LESSER) | 247,069,176 |
| [VNote 4.22.0](https://github.com/vnotex/vnote/releases/tag/v4.22.0) | [LGPL-3.0](https://github.com/vnotex/vnote/blob/420497103ca97b69c8f653c0fca015d423fd8847/COPYING.LESSER) | 247,339,512 |
| [Seafile 9.0.21](https://github.com/haiwen/seafile-client/releases/tag/v9.0.21) | [Apache-2.0](https://github.com/haiwen/seafile-client/blob/d402473252418d5d60d6290e15eefe4ef896684d/LICENSE) | 192,599,232 |
| [Seafile 9.0.22](https://github.com/haiwen/seafile-client/releases/tag/v9.0.22) | [Apache-2.0](https://github.com/haiwen/seafile-client/blob/7a4612edf06e8a72198df199d6c96712c8616077/LICENSE) | 193,250,496 |

源码许可记录仅表明该提交的指定文件内容。发布摘要不能证明供应商独立签名、二进制与源码可复现对应、第三方组件完整许可、商标使用或再分发许可。Saber 两版体积差异较大，应对比入口和依赖，不能据此推断功能或触控能力。海文同步需要自有或获授权的服务器，离线查看登录界面不能证明同步成功。

## Ghost Downloader 独立候选（幽灵下载管理器）

选择名 `ghost-downloader`。固定值见 [ghost-downloader.json](ghost-downloader.json)，使用独立清单摘要绑定报告。2026-12-30 UTC 通过 `git ls-remote` 重新确认两个轻量标签的提交，经匿名 HTTPS 从对应固定提交读取 LICENSE 全文，均为 35,149 字节、SHA256 `3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986`（GPL-3.0 源码根许可）。两版的官方网页展开资产摘要与上一轮 `domestic-source11` 记录一致；本次匿名 REST 复核返回 HTTP 403，release ID、asset ID 和精确字节长度取自此前固定元数据，仍须由正式静态审查再次核验。

| 官方 amd64 资产发布 | release ID / asset ID | bytes |
| --- | --- | ---: |
| [4.7.1](https://github.com/XiaoYouChR/Ghost-Downloader-3/releases/expanded_assets/v4.7.1) | 497077851 / 939445476 | 79,948,280 |
| [4.7.3](https://github.com/XiaoYouChR/Ghost-Downloader-3/releases/expanded_assets/v4.7.3) | 499677224 / 952904567 | 81,558,008 |

[4.7.3 发布说明](https://github.com/XiaoYouChR/Ghost-Downloader-3/releases/tag/v4.7.3) 记录桌面 Feature Pack 市场及第三方插件的管理能力，还涉及自定义 Registry、可选镜像加速等网络功能。报告将默认状态、外发行为、插件来源与授权保留为独立待审项。源码文档无法确认这些能力的实际默认运行状态和完整第三方许可。在此项获得审查结论之前，保持候选待审和新增应用计数 0；本次仅核实公开元数据、许可证和发布说明，未获取或运行任何 AppImage。后续隔离 VM 仅使用回环服务自制文本和图片，核查普通下载、任务保存、启停、升级、卸载及关闭时的外发行为。真实媒体、外部下载源、代理及平台解析功能不进入此验收范围。

## 触发和证据

先运行 `python3 -IB -m unittest discover -s tests -p test_portable_pair27.py`。经集成负责人安排，在 `bzm2008/ming-os` 的 `codex/ming-os-27-release` 分支单独提交 `tools/qa/portable27/request.json` 才会触发。请求示例如下，可选其中一至三款，不得重复。再次请求时更换 run 值。

```json
{"schema":"ming.portable-pair.v1","brands":["saber","vnote","seafile"],"run":"review-1"}
```

- 临时只读令牌仅限元数据步骤，固定 API 路径，不跟随重定向。下载步骤使用空白环境中的真实商店下载函数，支持 [GitHub 官方公开资产接口](https://docs.github.com/en/rest/releases/assets#get-a-release-asset) 直接返回正文或一次跳转到受限 CDN。只记录主机和状态，不保留临时签名 URL。若 API 明确返回 403 且剩余额度为零，只允许静态审查使用已交叉验证的官方网页资产地址。该情况会使商店匿名路径验收失败。
- 在非 root、无网络、只读挂载且清空 Linux capabilities 的容器内再次核对文件和摘要，复用兼容中心的 ELF、Type-2、amd64 解析及 [Debian unsquashfs](https://manpages.debian.org/trixie/squashfs-tools/unsquashfs.1.en.html) 的目录和指定文件只读输出。没有挂载 AppImage、执行包内文件、启动脚本或运行安装流程。
- 每款只保留 `portable27-<brand>-<attempt>` 中的 `report.json`。检查两条版本的 `source_verified`、`anonymous_store_verified`、`download_verified`、`inspected` 和 `analysis.review_flags`。绿色工作流仅说明这两版完成静态取证和常规匿名获取。入口风险、间接脚本、特权标记、沙盒禁用、自动启动和服务迹象均须复审。扫描只覆盖指定入口、有限钩子和路径，二进制字符串可能误报，缺少线索也不能证明安全。
- 管理器不会为 AppImage 自动提供运行沙盒。候选仍需隔离 VM 验证桌面启动、实际子进程、网络与自启、升级、回退和卸载保留数据。所有发布、安装和计数状态保持未通过。

## Readest isolated publisher pair (Dot QA)

[Readest's Linux page](https://readest.com/download/linux) identifies the native
amd64 AppImages and upstream release channel. The separate branch
`dot/ming-27-ecosystem18` accepts only the exact Readest case in
`readest-request.json`; the regular release QA branch cannot select this case.
The two pins in `readest.json` bind the tag, commit, GitHub asset length and
published hash for [0.12.20](https://github.com/readest/readest/releases/tag/v0.12.20)
and [0.12.26](https://github.com/readest/readest/releases/tag/v0.12.26).
The fixed source LICENSE is not a complete binary redistribution analysis.
Track Chinese search terms as “Readest 电子书阅读器”, “阅读”, “电子书” and “EPUB”.

Only the archive structure and the exact Store transport receive a static
receipt. Do not run either package, install into an ISO, change sandbox
settings, or test with a real library or service account. In particular,
the historical version is not a recommendation to install old code; check the
[upstream security policy](https://github.com/readest/readest/security) before
any downstream rollout. New-brand and actual upgrade counts remain zero.
