# 办公软件双版本预审

当前优先核对 **ONLYOFFICE Desktop Editors 9.4.0-129 → 10.0.0-169 (amd64)**。允许的下一步仅为静态补审。未安装、启动或升级，尚无沙盒、首启协议、离线可用性或完整授权结论。已有星火同包名，渠道优化不计新增应用。Papyrus 继续按原主引擎方案运行。

## 已复核的证据

| 任务 | 可复查的结果 | 限制 |
| --- | --- | --- |
| [52556601224](https://github.com/bzm2008/ming-os/actions/runs/52556601224) | 三款各两版文件下载并核对长度、摘要 | 全部停在 retrieved，不足以判断可运行性 |
| [52556982240](https://github.com/bzm2008/ming-os/actions/runs/52556982240) | ONLYOFFICE 单项成功，另两项失败。精确来源提交 `77b4b11667be0e86222e4033545edb45ef96c6d2`，ONLYOFFICE 收据 SHA256 `55aba6e0cdd0092dd141bd2aee2aba1ab76372f1f3e0f49c1ecca8cfaa2449ef` | 整个矩阵失败。不能把单项成功扩大为全部通过 |
| [52557516413](https://github.com/bzm2008/ming-os/actions/runs/52557516413) | 思源 3.9.0、3.9.1 已按 `org.b3log.siyuan.desktop` 复核入口，指向 `/opt/SiYuan/siyuan` | 两版 postinst 均有网络、特权、权限调整提示，postrm 有网络提示。区分注释、URL 和实际命令，核实安装后是否修改权限或沙盒。暂缓 |
| 52556982240 Obsidian | 1.15.1、1.16.2 实际桌面项为 `md.obsidian.Obsidian.desktop` | 两版桌面项及 9 个 root 所有的可执行文件有组或其他用户可写位，维护脚本亦需复核。维持拒绝，不改包权限或启动参数 |

ONLYOFFICE [原厂 APT](https://download.onlyoffice.com/repo/debian/dists/squeeze/InRelease) 签名主钥为 `E09CA29F6E178040EF22B4098320CA65CB2DE8E5`。信任边界是厂商 HTTPS 公钥文件及固定 SHA256，收据未提供独立公示完整指纹，未声明 Valid-Until。两版的索引、GitHub 资产 digest、实包 SHA256 一致。

| 原厂稳定版 | 资产 ID | 字节数 | SHA256 |
| --- | ---: | ---: | --- |
| [9.4.0-129](https://github.com/ONLYOFFICE/DesktopEditors/releases/tag/v9.4.0) | 424077619 | 364644136 | `4271434e81be42b1559fd989d24bf6d413482f278dc6a5e328202a4fc1a18649` |
| [10.0.0-169](https://github.com/ONLYOFFICE/DesktopEditors/releases/tag/v10.0.0) | 636653419 | 279357060 | `2190edb4022a2ac2f6eee0f78815520f0e4ece1e8a1097c645a6f9b225c8b59c` |

两版 `opt/onlyoffice/desktopeditors/LICENSE.txt` 与各自源码标签 LICENSE SHA256 一致，源码为 AGPL-3.0。商标、字体、字典、其他第三方组件及分发许可另审。两版同一 8852 字节启动包装脚本 `/usr/bin/onlyoffice-desktopeditors` 带桌面注册特征。控制归档发现同一 postrm 与 triggers，未见 postinst/preinst。敏感路径统计、特殊权限、非 root 可写的 root 可执行文件各为零。仅有关键词和哈希不能断言卸载时无删除、无系统变更或 CEF 有沙盒。

## 可执行的补审

在已归档的任务目录下需有 run.json、jobs.json 和原始解压的 ming27-daily-pins-onlyoffice/report.json。执行 `python3 -IB tools/qa/daily27/office_pair.py reference <任务目录>` 可复核任务 ID、单项结论、收据原字节与两版关键字段。

独立工作流只接受发布开发分支上 `tools/qa/daily27/office-pair-request` 的明确变更。申请内容如下，当前提交不创建该文件。

```json
{"app":"onlyoffice","mode":"launch-audit","static_run":52556982240,"attempt":1}
```

工作流依赖发布分支现有的 pins_source.py、pins_inspect.py 和 productivity.json。匿名核验，拒绝时停止。两版新收据均需通过原有检查并命中固定包、签名者、资产 ID、许可、桌面文件、包装脚本及维护脚本记录。原包只能在隔离容器内流式读取；输出仅限 `report.json` 与 `office.json`。后者补充受限 Exec 形式、脚本操作类别、主 ELF 及候选帮助程序的摘要、权限和父目录。未知命令仅记录摘要；任一异常不批准 VM。固定路径缺失需审查精确归档，不能以同名猜测替代。即便文件清单齐全，人工仍需确认包装脚本调用关系、是否改默认 MIME、postrm 删除范围及 triggers 实际作用。保持 `vm_authorized=false`。

## 通过补审后的机测设计

1. 指定新候选的精确 ISO、源码与安装后包清单，使用 domestic27/OFFLINE-VM.md 的断网 KVM 生命周期。旧清单 52546966744 不含 gstreamer1.0-plugins-ugly、fonts-dejavu 元包、fonts-liberation、fonts-crosextra-carlito；已有 fonts-dejavu-core 不证明依赖满足。两版都要真实 apt 模拟并检查 t64 Provides，拒绝安装器替换已有软件或企业版。按目标系统签名 Debian 索引预取必要且合规的缺失依赖，只放入临时 VM 缓存。禁止添加厂商 APT 源、导入钥匙、绕过依赖或重打包。
2. 建立独立 QA 适配器，不替换共用白名单。对两版分别核对 desktop、包装脚本和实际编辑器 ELF 的归属、根拥有权、权限、命令及摘要。为 CEF 单独核查渲染进程及其子进程的真实归属、NoNewPrivs、Seccomp、沙盒禁用参数和可复查的隔离证据，未知时停止。现有单 ELF 或 WebKit 路径不能直接证明。若首启需登录、付款、接受协议，记录并停止，不点击厂商弹窗。
3. 每次使用新的 4 GiB、48 GiB 合成系统盘，独立只读介质含旧版、新版、损坏样例。旧版从本地 DEB 预览、拒绝并核对零变更，再单独授权安装。先核对 dpkg、系统和用户事务、无意外进程、源与 keyring、系统和用户自启及默认关联状态；再用正式桌面文件启动并核实编辑器真实窗口、退出和冷启。仅合成资料。
4. 同盘升级前验证损坏包拒绝与旧状态可读。升级后核对精确版本对、合成资料和应用状态、重新启动及正常退出。卸载需要匹配真实目录身份及受支持授权；缺入口就报告未验证。安装、启动、退出、升级、卸载和线上商店可获取性分别记账。绝不将 QA 许可外推成重分发许可或正式准入。
