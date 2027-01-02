# 27.0.3 私有离线更新验收

在同一个 GitHub 托管 Linux 作业中按顺序运行各组，每组使用独立的临时目录、虚拟机和报告，仓库 bzm2008/ming-os，分支 codex/ming-os-27-0-3。使用本次 GITHUB_SHA、GITHUB_RUN_ID 构建的完整 $RUNNER_TEMP/media，和 signedab2702 相同的 KVM、OVMF、guestfs、Pillow、Tesseract 中英文工具链，另需 xorriso、squashfs-tools、minisign、jq、util-linux 及可用的 loop/iso9660/squashfs。建议脚本启动时 /tmp 空闲至少 24 GiB。每组测试 2 GiB 来宾内存、最长 3000 秒，独立挂载和无网命名空间，不传令牌。

| 命令 | 目标与范围 |
| --- | --- |
| `bash tools/qa/signedab2703/check.sh uefi 26` | 精确 26 GiB，UEFI/GPT，新候选安装并连续两次合成签名更新 |
| `bash tools/qa/signedab2703/check.sh bios retail28` | 精确 28,000,000,000 字节，BIOS/MBR，同样的全周期 |
| `bash tools/qa/signedab2703/check.sh uefi legacy` | 48 GiB，另需 $RUNNER_TEMP/old2702/ming-os-27.0.2-amd64.iso，仅此一文件。先校验整包、原构建及四个初始用户文件，再装旧版，用旧版 CLI 将原封不动的 27.0.3 候选更新至 B |
| `python3 -B tools/qa/signedab2703/test_probe.py -v` | 本地小型检查，仅校验服务脚本、受限环境、版本契约和报告门槛。不启动虚拟机 |

只收集 $RUNNER_TEMP/signedab2703/report.json 及该目录的 session-*.png。失败时读取 checkpoint、failure.frames、failure.events，严禁上传私有目录、身份输入画面、串口、磁盘、私钥、合成包或认证资料。

## 证据范围

- 空白安装只连接一个可写 QCOW2 和候选只读光驱，QMP 精确盘长、分区表类型与两槽各至少 10 GiB 均需通过。实际安装器、首次本地密码、LightDM、桌面与 OOBE 开启监视复用既有测试。低于门槛的拒绝与空盘比较由安装器专项负责。
- 两次更新以同一个实装候选为起点。临时只读挂载该候选，覆盖两个版本身份文件后重压缩，形成 vm-test 27.0.3.1 和 27.0.3.2，均标记不可发布。它们是测试数据，版本号只用于严格递增和镜像内身份校验。代码仍为同一候选，未验证未来版本兼容性。legacy 作业不改包内 ISO。全部使用 /dev/shm 临时生成且签后立即移除的 Minisign 密钥。首包必须由发行公钥拒绝。私有挂载仅让测试命令看到对应测试公钥，原文件摘要必须保持不变。
- 第一包位于普通用户本地目录，第二包经只读 QEMU USB 大容量存储设备提供，使用 ISO9660 文件系统。先仅扫描并停止，然后在本地更新的真实暂存分区用受控临时文件施加压力，要求预检和安装明确拒绝。释放压力后再试。第二包在已观察到部分写入时由 QMP 拔出，要求失败并释放暂存、原事务不变；重新挂接同一副本并完成第二次安装。拒绝时检查非活动分区写入扇区计数和活动槽关键文件、引导选择。挂载点采样给出逻辑路径、实际源/设备号和可用量、观测到的峰值，不同路径可能共享同一文件系统，勿相加。采样不保证捕获每个瞬时峰值。
- 在离线来宾中通过已安装的 ming-update offline-scan、offline-stage、offline-status 完成真实更新，无产品更新器替换。升级确认取决于真实桌面登录、账户迁移与健康事务。最终 GRUB 单次返回前一槽，再默认进入已确认槽。独立读回文档内容/权限、用户密码一致性、便签、Dock、OOBE 及内核与 initrd。旧 CLI 原本会保留 ISO，和新版的回收行为分开报告。
- 新客户端用实际普通用户身份扫描，并在安装后核实普通用户的无路径状态查询。安装及旧客户端命令在测试服务的 root 上下文执行。扫描后停止只覆盖未确认时无暂存，不涵盖 GTK 选包、Polkit 取消或认证。手动返回上一槽也不涵盖故障自动回滚。未验证生产签名、网络 OTA、实体 USB、突然断电、Secure Boot 或实体机。
