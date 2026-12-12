# 可选 Flathub 后端候选

不改系统软件源，不通过提权后端，不默认安装 Flatpak 或启用 Flathub。Debian 13 用户通过 Debian 软件源安装 `flatpak` 后，商店会先请求用户同意，再用以下 JSON API：

- `ming-store-flathub catalog`：本地精选，不联网。应用 ID 为 flatseal、gimp 和 vlc。
- `ming-store-flathub status`：Flatpak 是否可用和此用户的来源是否启用。
- `ming-store-flathub enable --confirm`：在普通用户的 Flatpak 环境注册 `ming-flathub`。不变更已存在的其它来源；地址配置或公钥不符时停下，无法绕过签名。
- `ming-store-flathub details flatseal`：由 Flatpak 获取经过验证的应用元数据。
- `ming-store-flathub plan flatseal`：读取应用和基础运行时大小，不下载包。首次安装的显卡驱动兼容层、语言包和其它扩展按机器情况计算；估算值不是最终合计。贵流量或老机器需明显提示。
- `ming-store-flathub install flatseal --confirm`、`update`、`remove`：遵守应用 ID/架构/渠道白名单并读回当前安装状态；删除不会删除用户数据、共用运行时、或其他来源的软件。
- `ming-store-flathub list`：分开当前用户旗下、本来源的应用和来自其他来源的同名应用；不接管他人来源软件。

商店通过“更多来源”接入此后端。公钥来自 [Flathub 官方描述](https://dl.flathub.org/repo/flathub.flatpakrepo)，经实际 OSTree 仓库摘要验签确认，指纹 `6E5C05D979C76DAF93C081354184DD4D907A7CAE`。更换公钥或导出的 keyring 编码时，须在可信的 Debian 13 安装环境中重新验证，不要允许用户跳过签名。
