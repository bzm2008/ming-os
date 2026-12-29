# 断网本地 DEB 双版本验证

唯一触发入口是向 `codex/ming-os-27-release` 推送已审核的 `tools/vm27/domestic-request`。该文件需是普通 JSON 文件。下例中的尖括号需换成对应正式候选 image 作业及 build.json 中的原值。本测试代码不创建触发文件。

```json
{"image":"<run_id> <40位源码提交> <64位ISO SHA256> <字节数>","apps":["yank-note"],"attempt":1,"static_run":52522352495}
```

可以只选择一款。复跑相同候选的未通过项时增加 `attempt`，取值为 1 至 9999。每个矩阵项只启动一台独立新装的 4 GiB BIOS KVM，磁盘是 48 GiB 的临时 qcow2。安装结束后，按三个独立启动阶段验证同一盘。宿主使用没有外网接口的网络命名空间，客户机仅有回环接口。产品文件按候选提交校验，所有夹具仅存在于临时客户机内，绝不修改镜像、目录、Polkit 规则、hosts 或安装器。只使用一次性测试身份。

官方资产先由非特权、无密钥进程通过原 HTTPS 审核脚本下载。核对发布者仓库、两份 tag、API digest、大小、许可文本、包内身份和已审命令行。专用介质只含两份原包和一个无效文件，使用只读 USB 设备接入并按 ro、noexec、nodev、nosuid 挂载。宿主不执行软件。测试结束仅上传 `ming27-domestic-offline-<app>/domestic-report.json`，不上传安装包、磁盘、用户文件、参数、界面标题、截图、凭据或原始日志。

| 阶段 | 通过所需实证 |
| --- | --- |
| old | 仅目标包的离线 APT 模拟，实际 `ming-store --local-deb` 图形确认和独立 lxpolkit 授权，商店日志、dpkg install、官方入口和进程所有权、可见窗口稳定至少四秒 |
| new | 首先由 `ming-store --inspect-deb` 拒绝单独的无效文件并读回旧版，再通过图形入口安装新版本，验证 dpkg upgrade 精确版本对、应用资料文件内容与权限、实际重开 |
| remove | 只有镜像内存在相同 `vendor-official` 目录身份、版本、桌面项和摘要时才走商店搜索、详情、卸载、授权。核对用户和系统事务、dpkg 状态、入口消失和资料保留 |
| 每阶段 | 只在已核实请求、焦点、操作、测试账户和空密码框时由宿主提交一次。核对用户合成文档、安装器及授权文件与 hosts 未变。运行时只发送关闭窗口请求，驻留情况单列，随后关机。没有功能验证输入、账号登录、远程连接或代确认协议 |

没有目录时会保留已通过的本地安装和升级记录，报告 `store-removal-unavailable`，整项仍不通过。WebKitGTK 或 Electron 渲染进程若缺少 NoNewPrivs 和 Seccomp 证据，资料为空、仅文档保留或未完成卸载也不会通过。用户资料只比对实际生成的应用目录中最多 64 个非缓存小文件，不代表读懂应用数据语义。失败恢复仅覆盖损坏包预检拒绝后正常升级，未模拟解包阶段断电。关机后重开不证明关闭窗口会退出托盘进程。

本项不验证在线商店获取、厂商数字签名、协议接受、远程服务或日常功能。Another Redis Desktop Manager 两个已审 AppImage 桌面入口含禁用沙箱参数，禁止加入本轮运行矩阵。远控、协议待确认及未逐版审定的应用均不可通过修改请求加入。

## SwitchHosts 按需安装依赖的隔离复核

工作流 52514057938 在集成 02 的旧版安装预检停在 `apt-plan`，0 个动作，诊断提及 libwebkit2gtk-4.1-0。该证据保留，尚不能据此认定安装成功或确认唯一失败原因。Tiny RDM 已从请求中排除。SwitchHosts 以后仅在收录它的新候选上复核卸载。

```json
{"image":"<run_id> <40位源码提交> <64位ISO SHA256> <字节数>","apps":["switchhosts"],"attempt":5,"dependencies":"webkit41"}
```

1. 从该 ISO 只提取 dpkg 状态、三个 Debian InRelease 和对应 amd64 main Packages。容器基底固定为构建时的 Debian 13 摘要。非特权解析进程不接收厂商 DEB、主机配置或凭据，使用容器的 Debian 归档公钥验证全部 InRelease 和索引有效期、解压后长度和摘要。SwitchHosts 请求 libwebkit2gtk-4.1-0 和 libayatana-appindicator3-1。分别对候选基线解析这些包的新增依赖，从 Debian 官方 HTTPS 地址获取相同版本。不使用其他发行版、不接受现有包变更或额外安装推荐包，最多 64 个包及 180 MiB。
2. 独立核对下载的 SHA256、大小、包名、版本、架构。冷关机后用 guestfs 逐一比对已装机和 ISO 的包身份集合、三组索引内容。只向临时盘的空 APT 缓存放入精确文件，不安装依赖，不修改软件源或认证策略。原 ISO 没有这些缓存。
3. 断网客户机普通账户用系统 python3-apt 验证每个缓存文件是原索引受信 Debian main 候选，并证实尚未安装。模拟所列安装和配置必须完整且只包含对应应用的依赖集合与目标包。授权仍从原商店图形流程进入。关机后读回全部包名、版本和架构，旧版、新版、卸载各阶段都不允许其他变化。缺文件、过期、签名异常、额外修改或实际计划不一致即停止。
4. `dependency_cache.mode=prefetched-only` 表示已核验的预取条件。只有 `installed_by_store_transaction` 为真时才证明商店事务按需安装了这些依赖。在线依赖下载、无缓存安装和完整卸载另计。未命中正式目录仍保留 `store-removal-unavailable`。


## 试点失败证据与启动诊断

- 52516277224 中 SwitchHosts 预检提及 WebKitGTK 和 Ayatana，尚未安装。Rubick 的运行进程出现禁沙箱标记，该版本已从请求与来宾运行范围移除。历史静态元数据保留。
- 52517568524 中 Tiny RDM 旧版实际使用 5 份受信缓存、12 项 APT 动作。商店授权、事务及安装包集合读回成功，首开前停在 `desktop`。原报告不足以判断是入口、程序路径、权限、GIO 解析或包归属问题。
- 复核读取两版原始 DEB 中对应桌面文件与目标程序的类型、模式、是否由 root 持有及 SHA256，放在 `source_audit.old.payload` 和 `source_audit.new.payload`。来宾记录 `old.guest` 和 `new.guest` 的逐项结果。模式在原包为八进制文本，在来宾为整数，可用 Python 的 `oct()` 比对。命令必须与原命令精确相等，含空格的路径交由 GIO 解析。
- 即使后续启动失败，已完成的安装事务仍会核对磁盘和 dpkg 日志。仅 `transaction_disk_readback` 为真不代表窗口、沙箱、实际重开或卸载已通过。


## 原包静态审查和机测选择

52520270218 读回 Tiny RDM 两版的桌面文件和程序，原归档中均非 root 所有。凭据、安装权限和下载身份都不能替代文件所有权。禁止安装这两个版本，保留此前测试记录。SwitchHosts 两版在同次运行完成安装、冷启动升级和资料读回。窗口关闭后两版仍有驻留进程，未确认正常退出。两版均观察到一个 WebKit 进程，NoNewPrivs 和 Seccomp 计数均为零。集成 02 没有目录，未检验商店卸载。

静态模式不下载系统镜像、不启动 VM、不执行厂商程序。只向每一项的 GitHub Actions 产物 `ming27-domestic-static-<app>/audit.json` 写入核验数据。52522352495 已核对下列六款共十二个版本，静态结果符合进入隔离 VM 的条件。

```json
{"mode":"static","apps":["picgo","yank-note","motrix","drawio-desktop","marktext","openlist-desktop"],"attempt":1}
```

机测使用本文开头的请求，应用列表仅限静态通过的项目，可拆批。工作流在下载 ISO 前核对指定运行的仓库、分支、工作流、触发方式、单项任务结果与批准的两个发行物。重新取件后再次检查两份原包的身份、原始文件所有权、权限、命令、ELF 架构及原始文件摘要。任一版本不合格时保留审查结果并拒绝制作安装介质。不会重打包、代改权限或替换第三方入口。已签名的 APT 索引不代表厂商软件被签名。

Electron 启动测试在应用窗口稳定后检查包所属进程的实际 NoNewPrivs 和 Seccomp，运行时禁沙箱、没有渲染进程、样本不可读或限制未生效都不能判通过。OpenList Desktop 使用 WebKit 观测路径。关闭窗口只发送窗口管理器的关闭请求，`exited_after_close` 记录八秒内进程是否消失，不推定厂商弹窗已确认或托盘应用退出。普通功能、在线服务和远程连接都不在此范围。
