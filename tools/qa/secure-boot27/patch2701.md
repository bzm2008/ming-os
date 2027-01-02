# 27.0.1 隔离 Secure Boot 验收

在 `codex/ming-os-27-0-1` 上只通过提交 `tools/qa/secure-boot27/request-2701` 触发。单行、单空格、以换行结束。

```text
<ISO运行号> <40位源码提交> <64位ISO摘要> <字节数> <01至99的两位复验序号>
```

复验只改末尾的序号。要求 `ming-2701-iso.yml` 的同仓库、同分支、同提交 push 事件和唯一成功的 image 作业。集成 01 的运行号、源码和 ISO 摘要均被排除。旧版请求与工作流独立。产物名为 `ming2701-secure-<验收提交>-<序号>`，留存 14 天。

## 验收范围

1. 按构建回执核查介质、软件包、源码索引和不可发布标志。按签名 Debian 索引重新下载精确版本的四个启动包及 shim-unsigned，对照构建记录及实际文件。索引中已无对应版本时停止，不替换版本。核对光盘 FAT、shim、光盘专用 GRUB、MokManager 和内核，使用 OVMF 的 Microsoft UEFI 信任库与同版 Debian 公开 CA 验签。
2. 独立负例仅在临时目录创建没有内核的未签名 GRUB 标记盘，不挂载产品介质。普通 UEFI 必须运行标记程序，相同文件必须被带密钥的固件明确拒绝。无响应、超时、非光盘拒绝或矛盾证据均失败。
3. 使用两个独立无系统盘 VM 启动未修改的候选光盘，对照普通 UEFI 和已注册密钥的 OVMF。Secure Boot 路径要求到达 Live 界面，且内核明确报告安全启动及锁定，或使用原有受限终端观察器交叉核对 efivarfs 和 lockdown。只接受真实读回。
4. 再开一台独立的 4 GiB Q35/KVM VM，启用 SMM 和受保护的 pflash。用正常安装器安装到新的 48 GiB 稀疏虚拟盘，卸载光盘后登录，确认 SecureBoot=1、SetupMode=0、内核锁定、运行内核、根 UUID、普通用户以及 PK、KEK、db、dbx 保持原样。停机检查厂商与回退路径、引导配置和磁盘版 GRUB 的签名及文件摘要。检查 BootCurrent 是否指向注册项，具体以 installed-chain.json 为准。

三项运行观察相互独立。须验收工作流成功，且 negative/control-result.json、live/live-result.json、install/installed-result.json 同时通过。保留已脱敏的回执和限定截图，禁止上传临时磁盘、固件变量文件、串口原文、登录凭据和终端输入。

不证明回退路径强制冷启动、A/B 更新、完整根文件系统或 initramfs 的密码学认证、实体机固件兼容性、线上签发或公开发布。测试不申请、创建或导入任何签名密钥。
