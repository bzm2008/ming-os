# Papyrus 随 Ming OS 更新

Papyrus 文档工作台没有独立应用更新器。预览仍可本地试装；面向已安装用户的更新通过 Ming OS 的签名系统清单选中 APT 包，完整 ISO 则可在构建时安装同一已批准的 Debian 包。下面只生成本地候选，不启用发布、不配置系统源，也不改变任何现网清单。

## 生成离线候选

需要 `dpkg`、`dpkg-dev`、`gzip`、GNU 基础工具、Python 3 和现有构建脚本验证过的 `python_pptx-1.0.2-py3-none-any.whl`（SHA-256 固定，拒绝不同内容）。把候选版本替换为这次批准的版本；相同版本不要复用来发布不同内容。

```sh
apps/papyrus/stage-system-ota.sh 0.1.0~preview5 \
  /path/to/python_pptx-1.0.2-py3-none-any.whl ./papyrus-ota-staging
```

输出包括可安装的 `ming-papyrus-workbench_<version>_all.deb`、`SHA256SUMS`、Debian 13 amd64 的本地 APT 索引、未签名的 `Release` 以及 `papyrus-apt-packages.json`。索引明确包含架构无关的包；此构建不下载其他依赖，不包含桌面办公编辑器、原生侧栏插件、模型或登录凭据。包的本地浏览器摘录入口在同时安装若蘅互通包时可用。

`papyrus-apt-packages.json` 只含精确的版本选择字段，例如：

```json
{"apt_packages":["ming-papyrus-workbench=0.1.0~preview5"]}
```

这是候选字段，不是能提交到设备执行的 OTA 清单。**不能用 `trusted=yes` 或允许不安全的源绕过签名。**

## 发布门禁（待操作员在受管发布环境验收）

1. 审核包文件清单、依赖及哈希，确认新版本大于目标设备现有版本。
2. 将同一 Debian 包放进 Ming OS 设备已信任的 APT 源，由该源产生并签名正式 `InRelease`。官方商店目录与系统 APT 是两条通路；把包上传 GitHub 或签名应用商店目录，不会使系统 APT 自动找到它。
3. 在隔离的 Debian 13 测试机上用已配置信任密钥的 APT 查看精确版本和来源，验证能解析 Debian 依赖。不绕过签名、不用生产账户。
4. 把精确选择字段并入经批准的 Ming OS patch/minor 清单走既有 Minisign 发布流程。完整 ISO 走原有 ISO 发行及校验流程，且必须单独明确选择将 Papyrus 工作台包纳入镜像。本脚本不改动现有默认镜像。
5. 用现有「Ming 设置 → 系统更新」路径实机跑一次升级；保留正常旧用户文档，启动新版本，验证离线新建/打开/导出及浏览器摘录。Scallion 与可选编辑器分开检查。

原来的 `papyrus` 1.1 厂商包、旧 PDF 助手和 `ming-papyrus-workbench` 不是同一个 Debian 包。本候选不删除或覆写旧软件的文件，也不会自动迁移旧稿件。

## 本地回归

```sh
MING_TEST_PPTX_WHEEL=/path/to/python_pptx-1.0.2-py3-none-any.whl \
  python3 -m pytest tests/test_papyrus_system_ota.py
```
