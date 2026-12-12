# 微软 VS Code 公开渠道验收候选

这是独立的只读审计和核验下载工具，不注册 APT 软件源，不安装软件，也不接入 UI 或构建。普通账户运行：
- `python3 assets/ming-vscode-audit.py`：固定官方端点和主密钥，验证 InRelease 的签名、日期、stable 和 amd64；校验 Packages.gz SHA-256 后，仅选择 code 的最新可识别版本。
- `python3 assets/ming-vscode-audit.py --download-to <目录>`：另行同意下载的用户可在指定目录得到验签链覆盖的 DEB。上限 300 MiB；检查完整文件大小及 SHA-256，再核对 dpkg-deb 读出的包名、版本和架构。不执行任何安装脚本，不覆盖已有文件。

不要把该支持标成可一键安装：微软官方的包可以引入新的 APT 源。若将来走商店受控的安装流程，需要实际隔离 Debian 13 VM，验证明确不加源的配置和首次安装/重装的行为，并对安装前后的源与信任公钥状态做核对。现阶段不要预装或默认推荐；这个软件的体积明显不是轻量优先。
