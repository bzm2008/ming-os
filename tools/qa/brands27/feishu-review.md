# 飞书 8.4.23-0 的隔离验收范围

该 Linux amd64 DEB 的包名是 bytedance-feishu-stable，来源为飞书官网 Linux Beta 选择器。保留 Beta 标记。[第一次完整下载](https://github.com/bzm2008/ming-os/actions/runs/52549340116) 的 434,777,920 字节对象及 [静态复核](https://github.com/bzm2008/ming-os/actions/runs/52551471994) 指纹一致。完整 SHA256 为 5212a8706d24c34fdf472850295a8e0d5a2f6843b46274905fbd896474bcbd46，来自项目实测。选择器的短 hash 不计为厂商 SHA256 或签名。

静态复核提交为 311ce5e2f48da15ccded21c987a86b95e5c0a00d。原始 brand-report.json 的 SHA256 为 70c7928453dbb523752bb033d07fafe8be4172238bdb849ebf357a16986e7b0f。对 control 与 payload 取稳定 JSON 指纹，结果为 bf7bcc1ac5f43ff76135a895f2c3eaf22a115a01aaf2c503796f33d3091cd09f。每次动态取证前都要在禁网容器内重新读取精确对象并匹配该指纹。只允许来自官网选择器的 lf26-ug-sign.feishucdn.com 和 lf9-ug-sign.feishucdn.com 两个精确节点，不保存临时参数。

2026-12-30 更新。重新读取飞书官网 Linux x64 DEB 选择器时，同一个 8.4.23 版本、原始发布元数据和文件路径还返回了 lf3-ug-sign.feishucdn.com。把该节点加入隔离下载复核范围，仍然不接受泛域名、改写的下载地址或变更的包。必须核对全部 434777920 字节、项目已有 SHA256、控制脚本与负载指纹，不能据此放行商店。

## 已知行为

- 三个维护脚本和桌面文件的 SHA256 见 [飞书固定记录](feishu-pin.json)。入口由包内 /usr/bin/bytedance-feishu-stable 符号链接指向 /opt/bytedance/feishu/bytedance-feishu，后者是 1,712 字节的包装脚本。还需复核 /opt/bytedance/feishu/feishu 主 ELF。未检测到静态清单中的特权文件或修改软件源、密钥、系统服务、关闭沙盒的特征。静态匹配无法覆盖所有运行时行为。
- postinst 149–249 包含桌面入口复制、调整权限和读取用户目录配置的条件代码。第 179 行的属主调整只按该精确脚本和行号列入隔离观察。安装步骤还包含关闭正在运行客户端的逻辑，故只允许单一合成账户的全新系统。
- postinst 369–405 可能在系统安装身份下调用厂商的插件部署功能。prerm 16–35 有相应卸载路径。首次静态清单未检查可选 libdeploy_alchemy_plugin.so 的存在性。动态取证前额外识别该精确路径、ELF、大小、归属、权限和摘要，并在关机后独立核对。仅允许系统授权后的 DEB 维护流程，绝不直接执行厂商脚本或插件部署命令。

## 取证限制

只允许新的四字段候选、4 GiB 无网卡的全新一次性 KVM 和只读安装介质。使用真实 Ming Store 本地 DEB 入口和独立合成授权，不接受协议或登录。检查 libgcc1 虚拟依赖实际提供情况，由 APT 决定安装计划。单独记录动态部署信号、启动项、软件源、密钥、策略、账户变化和进程驻留。比较范围为固定路径快照，不能证明所有文件系统变化。只输出固定分类和布尔值，不导出安装日志、账号资料或凭据。

此案例强制 release_hold 为 true。即便开窗和重启重开均成功，仍只作为隔离证据，不能算作上架、升级、登录或会议验收。任何未审核的持久变更或权限异常都会中止后续阶段。既有历史失败不改写。
