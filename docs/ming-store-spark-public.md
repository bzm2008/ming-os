# Ming Store Spark Public Provider

Ming Store exposes a `spark-public` source adapter for the public Spark catalog.
It consumes the published category JSON for presentation only and resolves an
installable artifact only after the signed `InRelease` and `Packages` indexes,
package identity, architecture, path, and SHA256 all agree.

The adapter does not install or launch the Spark Store client, APM, ACE, aptss,
or any vendor helper. It does not scrape private APIs, redistribute private
packages, or bypass access controls. A missing or unverified Spark archive
key keeps the provider in browse-only mode.

Upstream attribution: `spark-store-project/spark-store`, licensed under
GPL-3.0-or-later. Ming Store is an independent compatibility adapter and does
not copy the Spark Store client UI or code. The public endpoints used by the
adapter are documented in the source configuration at
`assets/ming-store-catalog/spark-public.json`.

## 星火候选接入

- 候选配置使用山东大学的星火公开镜像。镜像提供的索引须由原有固定星火公钥验签；只有索引中包名、版本、文件路径、架构与安装包 SHA-256 全部核对通过，才可由应用商店授权安装。
- 优先使用签名清单中较小的压缩索引，不能把未通过的索引或部分下载当作可用。部分分类不可用时，仅把本轮成功加载并匹配签名索引的条目列为可安装；完全无法联网刷新时，缓存仅供浏览。
- Ming Store 在候选版本启用该软件源，并提供单独的「星火软件源」和「Debian / Ming 仓库（备用）」筛选入口。Ming 官方条目仍保有原优先级；普通应用的合并检索优先可用星火条目，其次 Debian。未通过验证的星火条目不覆盖同名 Debian 条目，应用商店也不在已授权的安装过程中静默更换软件包或软件源。
- 不新增系统级 APT 源，不改变 Debian 系统组件、依赖和安全更新的渠道。系统核心包、要求旧兼容运行时的软件不走星火直接安装；软件是否与 Debian 13 兼容需要逐个验证。
