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

## 触发和证据

先运行 `python3 -IB -m unittest discover -s tests -p test_portable_pair27.py`。经集成负责人安排，在 `bzm2008/ming-os` 的 `codex/ming-os-27-release` 分支单独提交 `tools/qa/portable27/request.json` 才会触发。请求示例如下，可选其中一至三款，不得重复。再次请求时更换 run 值。

```json
{"schema":"ming.portable-pair.v1","brands":["saber","vnote","seafile"],"run":"review-1"}
```

- 临时只读令牌仅限元数据步骤，固定 API 路径，不跟随重定向。下载步骤使用空白环境中的真实商店下载函数，支持 [GitHub 官方公开资产接口](https://docs.github.com/en/rest/releases/assets#get-a-release-asset) 直接返回正文或一次跳转到受限 CDN。只记录主机和状态，不保留临时签名 URL。若 API 明确返回 403 且剩余额度为零，只允许静态审查使用已交叉验证的官方网页资产地址。该情况会使商店匿名路径验收失败。
- 在非 root、无网络、只读挂载且清空 Linux capabilities 的容器内再次核对文件和摘要，复用兼容中心的 ELF、Type-2、amd64 解析及 [Debian unsquashfs](https://manpages.debian.org/trixie/squashfs-tools/unsquashfs.1.en.html) 的目录和指定文件只读输出。没有挂载 AppImage、执行包内文件、启动脚本或运行安装流程。
- 每款只保留 `portable27-<brand>-<attempt>` 中的 `report.json`。检查两条版本的 `source_verified`、`anonymous_store_verified`、`download_verified`、`inspected` 和 `analysis.review_flags`。绿色工作流仅说明这两版完成静态取证和常规匿名获取。入口风险、间接脚本、特权标记、沙盒禁用、自动启动和服务迹象均须复审。扫描只覆盖指定入口、有限钩子和路径，二进制字符串可能误报，缺少线索也不能证明安全。
- 管理器不会为 AppImage 自动提供运行沙盒。候选仍需隔离 VM 验证桌面启动、实际子进程、网络与自启、升级、回退和卸载保留数据。所有发布、安装和计数状态保持未通过。
