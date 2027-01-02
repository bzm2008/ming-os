# 27.0.3 整盘安装容量验收

仅在 `refs/heads/codex/ming-os-27-0-3` 的 GitHub 托管 KVM 作业内运行。
沿用下文同作业候选镜像目录、工具和导出限制。必须显式指定
`TEST_BUILT_2703=1`，只接受该次构建、对应提交与运行 ID 的 27.0.3 原始镜像。
旧版重打包光盘、旧容量用例与历史结论不能用于本轮验收。

```bash
failed=0
for firmware in bios uefi; do
  for capacity in 25.99 26 retail28; do
    TEST_BUILT_2703=1 bash tools/qa/installer2702/check.sh exact "$firmware" "$capacity" || failed=1
  done
done
exit "$failed"
```

- `25.99` 为 27,906,549,760 字节，按 512 字节扇区向下取整。要求可见 26 GiB 下限、
  隐藏抹盘入口、QMP 冻结后无写入和丢弃请求，停机后与同容量空盘逐逻辑块相同。
- `26` 恰为 27,917,287,424 字节，`retail28` 恰为 28,000,000,000 字节。
  从真实图形安装器完成安装、拔出光盘独立登录和正常关机，再以只读方式检查分区、
  文件系统 UUID、实装构建标识、引导文件、个人分区和可用空间。
  /boot 为 1 GiB，A/B 各至少 10 GiB。全新整盘安装的 /home 使用全部剩余空间，
  下限 4 GiB。格式化后可用空间以读回值为准，不能把分区长度当作可用空间。
- 如需单独验证手动保全，可执行
  `TEST_BUILT_2703=1 bash tools/qa/installer2702/check.sh exact manual`。
  手动根分区下限保持 16 GiB，不创建 A/B。已有安装无需调整分区。
- 导出 `$RUNNER_TEMP/floor-results/<固件>/<容量>/{report.json,*.png}`。
  这里的空间记录只反映新装后的状态。签名升级、断电恢复、近满盘及回滚另行实测。
  实体磁盘、4Kn、Secure Boot 均不在这组六项范围内。

---

# 27.0.2 手动保全和容量复测

继承 QA 源 `d2fe61c0009ce0a0d28b3dd2764f3035d8c0574d`。保留文末历史失败记录，
只移植仍在使用的夹具。仅限 `bzm2008/ming-os` 的 `codex/ming-os-27-0-2` 分支、
GitHub 托管 Linux/KVM、独立网络命名空间、临时合成 QCOW2。只允许导出截图和
JSON，禁止上传光盘、虚拟磁盘、账户表单和串口。

## 已核对的旧证据

- [52980658472](https://github.com/bzm2008/ming-os/actions/runs/52980658472)
  两种固件 27.99 GiB（30,054,033,408 B）均提前拒绝，整盘与空盘相同。
  其他容量在 OCR 环节失败，未通过。默认重打包复测不重跑该负例。
- [52982190953](https://github.com/bzm2008/ming-os/actions/runs/52982190953)
  28 GiB 的 RC3 到 27.0.1 双固件升级回退已通过。没有在 27.0.2 上复用结论。
- [52982190814](https://github.com/bzm2008/ming-os/actions/runs/52982190814)
  28 GiB 的新安装与同版暂存脚本因 `proof` 函数覆盖报告路径失败，无可采信的最终报告。
  上游 `7c7a71eb` 已更名，现按固件和容量分目录保存。标称 32 GB 与手动安装也需补证。
- [53131785257](https://github.com/bzm2008/ming-os/actions/runs/53131785257)
  手动安装在选择 ESP 下拉项前停止。两套旧 Linux 启动基线成功，未确认分区操作。
  回放原始 `mount-options-1.png`（SHA-256
  `63a7cab9377d18e855e17f311568ce08bea8abfb50492cf9fd57326b759bba86`）可见
  八项，第一项为 `/`，第三项为 `/boot/efi`。原代码可识别行和斜杠，但未能
  以英文 OCR 确认第三项。改用经原图核对的完整字形，另核对中间的 `/boot`；
  点击后仍须确认编辑器内容、保留或格式化选项、表格实际挂载列及最终操作摘要。
  53000975253 的 `/bt/efi` 继续拒绝。图像回放不计实装或保全通过。

## 单次输入诊断

`manual-input-NN` 使用单独绑定 SHA 的临时 Live 光盘。它调用同一套手动分区控件，
只到合成账户页。不会生成密码、确认安装、导出表单或原始串口。与普通验收入口互斥。
仅在 QEMU 标记、无网卡、固定 Live 版本、合成磁盘和 Calamares 父进程匹配时读取
窗口归属和输入法分类。对照默认键盘与同一 VM 热插 USB 键盘前后两种 QMP 方式、
Tab 控件移动和 Caps LED 往返。USB 枚举不证明单次键盘事件对应的设备。
若无任何成功输入，再申请正常窗口激活，焦点确认后用 Live 用户关闭一次输入法并读回。
检查两盘与独立夹具逻辑内容完全相同。全程仅保留 `manual-input/report.json` 和
介质回执。即使 `diagnostic_complete` 为真，`passed` 也保持假，不能作为装机凭据。

## 两种执行入口

1. 小组件验收工作流 `.github/workflows/ming-2702-preserve-accept.yml` 只由指定分支
   的 `tools/qa/installer2702/accept-request` 改动触发，单行带换行。接受
   `preserve-all-NN`（手动、标称 32 GB、28 GiB）、`manual-only-NN`、
   `floor-only-NN`、`retail-only-NN` 或 `boundary-only-NN`，NN 为两位数字。
   只从 [52952548523](https://github.com/bzm2008/ming-os/actions/runs/52952548523)
   读取原 27.0.1 光盘和回执。由 SHA-256 固定六个构件的输入及构建器，
   分区模块以 Debian 固定原始包重编译。仅本工作流内复用 QA 光盘。
   28 GiB 另用原 27.0.1 光盘做离线同版本 A/B 健康失败、回退和再暂存。
2. **真实候选** 在同一 GitHub 作业的仓库根目录使用下列入口。
   作业须已配置上述工作流的 KVM/guestfs、OCR、GRUB、xorriso 和 squashfs 工具，
   且 `$RUNNER_TEMP/media` 内为本次构建输出，含完整来源和 profile。
   依赖主树的 `run.verified_iso`、`initial_owner.detect` 正式支持 27.0.2。
   强校验 27.0.2、当前提交、运行 ID、光盘摘要、实装 build ID 和模块 SHA-256。
   不读取重打包介质、不修改生产身份验证器、不走旧版同版暂存。跨版本签名和回滚仍由独立工作流验证。

```bash
bash tools/qa/installer2702/check.sh exact manual
for firmware in bios uefi; do
  for capacity in 27.99 28 retail32; do
    bash tools/qa/installer2702/check.sh exact "$firmware" "$capacity"
  done
done
```

任意单项可单独运行。只取 `$RUNNER_TEMP/manual-install/{report.json,*.png}`
和 `$RUNNER_TEMP/floor-results/<固件>/<容量>/{report.json,*.png}`。
每个容量读取 QMP 的字节数，单列起始字节、4 KiB、1 MiB 对齐，低于 4 KiB
对齐会阻断本次验收。单独报告是否已证明 1 MiB，不能据 4 KiB 冒称 1 MiB。
容量、介质与功能结果独立于手动模式，后者失败时仍继续各自的检查。

手动模式用已有两套可引导合成 Linux 的只读独立冷启对照。安装时两盘都可写，
按驱动器和卷名认出目标行，确认下拉中实际可见的 `/` 与 `/boot/efi`，
复核 ESP 保留和 boot 标志、目标格式化、OK 控件、返回表格和操作摘要。
只从主盘登录时断开副盘和光盘，以 QMP 确认。比较主盘 GPT 两端、旧根、
个人数据分区、ESP UUID 和 Ming_OS 之外的文件，整块副盘再逐逻辑块比较。
新系统必须是保留双系统模式且禁用大版本 A/B，旧系统都须能从各自磁盘独立启动。
缺任一证明不得通过。私有 QEMU 只覆盖 OVMF/GPT，不能代表已有同名厂商目录、
真实多系统、实体盘、4Kn 或安全启动。

---

# 铭 OS 27.0.2 安装器隔离验证

下文为旧分支 `dot/2702-installer-20261231` 的历史验收范围。不能用于签名、官网、OTA 或支持承诺。
已发行 27.0.1 的最低整盘容量仍为 32 GiB。源码候选将门槛统一降到
28 GiB（30,064,771,072 字节），但不改变 /boot 1 GiB、A/B 各 10 GiB、
/home 至少 6 GiB、UEFI ESP 512 MiB 和 8 MiB GPT BIOS 引导保留区。
标称 32 GB 是 32,000,000,000 字节，约 29.80 GiB。不要把压缩 ISO 字节数
当作实装、解包、暂存或回滚的空间需求。24 GiB 不支持整盘方案。

- `ming-2702-partition-lab.yml`：在两份已归档的精确 ISO 上使用同一预分区
  UEFI/KVM 夹具，查看整盘模式和手动模式。不会进入最终安装确认。比较主盘和
  可写副盘的全部逻辑块。界面录像/快照不等于实际安装。不能据此推断原反馈人
  选择了哪个选项。
- `ming-2702-disk-floor.yml`：校验 27.0.1 原 ISO 后，从 Debian 固定版本
  编译候选分区模块；只重打包六个安装器构件用于测试。读取原版 ISO、内核、
  initramfs、EFI 文件和重打包摘要。原版发行证明从未赋予重打包。CI 不上传
  测试 ISO、虚拟磁盘、账户字段或串口原文，仅上传合成装机截图和限定字段。
- 来源测试：对 SeaBIOS/MBR 和 OVMF/GPT 各用精确的 27.99、28、标称
  32 GB、32 GiB、48 GiB，不把 32,000,000,000 字节四舍五入成 32 GiB。
  最小样本需在账户页前拒绝，并逐逻辑块与空盘相同。正例必须实际从独立新盘
  登录后再读回分区、文件系统使用量、root/boot 余量和启动记录。
- 28 GiB OTA 夹具只通过已经安装的正式暂存程序读入精确的 27.0.1 原镜像，
  刻意在备用 B 槽构造健康失败，观察 A 自动回退；再次暂存后健康 B 登录。
  回读合成个人资料的权限、inode、内容摘要及事务状态。这是同版 A/B 验证，
  不是未来 27.0.2 的跨版、线上签名或真实用户资料验证。预留容量根据实测
  文件系统可用量和暂存采样判定，不以源码用例代替。
- 计划中的手动安装常规试验只在合成已经分好区的 ext4 目标上勾选格式化；
  现有 UEFI EFI 分区只设置挂载，不允许格式化。用同盘早期启动文件启动合成
  Linux 对照，测其旧 EFI 文件、旧根分区、数据分区、副盘、分区表在安装前后的
  摘要，并再次引导旧系统。共享 ESP 内允许增加 Ming_OS 专用文件和 NVRAM
  记录，不能声称共享 ESP 容器本身完全未写。已存在同名 Ming_OS EFI 目录、
  物理磁盘、4Kn、Secure Boot、错误选择真实旧分区以及手动 BIOS 多系统启动
  列为单独的验收范围。

所有路径必须在 GitHub 托管 runner 的独立网络命名空间运行，仅连接新建
临时磁盘与固定摘要的光盘。未通过真实对应项目之前，不降低线上门槛。

## 2027-01-01 手动保全追加验收记录

- [52998460356](https://github.com/bzm2008/ming-os/actions/runs/52998460356)：
  第一轮合成旧盘进入 UEFI GRUB，但 GRUB 未按 ext4 UUID 找到内核，未启动安装器。
- [52999638983](https://github.com/bzm2008/ming-os/actions/runs/52999638983)：
  合成 EFI 改为从自己的 FAT32 ESP 读内核/initramfs，再由真正的 Linux 内核
  只读挂载各自 ext4 旧根并切换到其 init。同盘旧系统及第二盘都在独立无 ISO、
  无网络、只读 KVM 中读出专属标记并正常关机。随后候选界面列出
  `/dev/vda1`（FAT32，OLDBOOT，512 MiB）与 `/dev/vda3`（ext4，ROOTQA2702，
  20 GiB），原 OCR 未定位 ESP；未有安装确认。
- [53000975253](https://github.com/bzm2008/ming-os/actions/runs/53000975253)：
  两套旧盘启动基线重复通过。由截图校验盘、分区名及卷标签后，真实选中
  `/dev/vda1` 并打开编辑器；“保留”单选项保持选中。“esp-keep.png”显示
  测试驱动逐键输入 `/boot/efi` 时漏了两个 `o`，实际框内为 `/bt/efi`。
  路径断言按设计停止，未点击此对话框的确定，未确认安装或发起格式化。
  **既未观察到这里无法选择 ESP，也未通过完整手动保全验收。**
  下次应从 Calamares 自带的下拉选项选择精确挂载点，核对保留状态、对话框
  底部确定键和返回界面的挂载表，再在只允许目标写入的隔离环境继续。
- 标称 32 GB（32,000,000,000 B，约 29.80 GiB）的完整 UEFI 实装附加阶段
  因手动验收未过而跳过。先前 48 GiB BIOS/UEFI 冷启、登录和关机有记录，
  后续失败的证据只涵盖 **1 MiB 起始对齐检查**，不等同于两者的 4 KiB 对齐实测。
- 无真实磁盘、个人数据、部署、正式 ISO、发行签名或生产渠道变更，27.0.1
  正式安装门槛不变。一次夹具复验和一次 UI 定位复验均已收尾，不再重复整轮构建。
