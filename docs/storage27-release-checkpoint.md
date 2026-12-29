# 27.0 正式候选存储检查点

本地分支 `codex/ming-27-storage` 基于 C04 的 `840c035a`。实现检查点依次为
`90ab6ad3`、`8e3e603f`、`906d5dff`、`c61e9689`。本记录不代表 ISO 或 VM 验收通过。

## 入口与当前边界

- 在「我的存储」侧栏或设置存储页选择「磁盘与保存位置」。安装环境与桌面共用
  `/usr/local/bin/ming-storage-plan inventory` 和无参数管理页。只读发现区分磁盘与卷，
  支持 GPT、MBR、未识别介质、EFI、恢复分区、加密和存储池签名。受保护卷不解锁、不修复。
  NTFS 无可靠休眠或脏标志时明确提示未知。已挂载卷沿用原有权限。没有把所有第三方挂载入口改成只读。
- 未挂载卷只在确认后通过 UDisks 申请只读。明确指定 ntfs 驱动及 norecover，
  ext3/ext4 加 noload。系统配置卷、挂载选项不受支持、身份或结果变化时拒绝继续。
  已挂载 XFS 可以加入，当前不为未挂载 XFS 发起日志回放。
  参考 [UDisks 2.10.1 选项](https://github.com/storaged-project/udisks/blob/udisks-2.10.1/data/builtin_mount_options.conf)
  和 [Filesystem.Mount](https://storaged.org/doc/udisks2-api/latest/gdbus-org.freedesktop.UDisks2.Filesystem.html)。
- 策略默认关闭。用户先加入已挂载的内置 ext4/XFS 私有目录，再授权自动保存，可设首选、撤销或关闭。
  仅授权的磁盘参与选盘。首选不可用时不改写首选，新文件由原应用按原有位置处理。
  `ming-storage-plan status` 给出预计位置与离线数量。每盘至少保留总量 10% 与 512 MiB 中较大者。
  通过旋转介质标志估计速度，读取可用的 ATA SMART 状态，缺测时不宣称健康。
  设备加密、逻辑卷和来源不明设备暂不参与自动写入。不移动系统包、Wine 前缀、凭据或应用数据库。
- 已接入铭录录屏和截图、互传接收保存对话框、Wine 官方安装包下载缓存。
  转存支持单个非隐藏个人普通文件，私有副本原子发布，原文件保留且不会自动释放原盘占用。
  不迁移扩展属性、执行权限、硬链接和隐藏目录。复制中断后先核实目标、清除记录，再手动重试，
  不自动覆盖同名文件。暂未自动挂载离线盘，重启时需由系统或用户按原有方式重新挂载。
- 未改动 Firefox 扩展、浏览器或全局 XDG 下载默认路径。后续可独立评估官方
  [AutoConfig](https://support.mozilla.org/en-US/kb/customizing-firefox-using-autoconfig) 固定只读模板。
  Firefox 在目录缺失时可能回退至默认位置。当前策略中 PromptForDownloadLocation=false
  也需实测是否锁定保存对话框。必须先验证手动设置优先、盘掉线不静默误写、
  更换挂载点不会误投及下载后再次打开和安装，再接入。不要拼接可执行配置。
  当前不支持任意第三方程序、整个 XDG 树或系统应用包的透明重定向。

## 验收入口

Mac 仅运行合成夹具和静态检查。以下子集 188 通过，37 跳过，另有 2 个子测试通过。
没有在 Mac 安装、挂载、访问实际介质或启动 CI。

```sh
uv run --offline --no-project --python 3.13 --with pytest python -m pytest -q \
  tests/test_storage*.py tests/test_ming_files.py tests/test_ming_share*.py \
  tests/test_ming_recorder_{backend,capture,color,ui,profiles,project}.py \
  tests/test_ming_store_wine.py tests/test_ming_toolbox.py
```

整合分支 `codex/ming-os-27-release` 的 `ming-27-storage.yml` 由主线程调度，
候选入口为 `tools/vm27/release-storage`，依赖主分支的身份检查和 run.py 适配。
仅允许隔离临时 QEMU 客户机、合成账户和内容，不得指向物理介质。
测试需 qemu-system-x86、qemu-utils、python3-guestfs、fdisk、e2fsprogs、
ntfs-3g、mtools、exfatprogs 和 OCR 工具。分区内容只生成在新建私有普通文件中，
宿主不挂载。不要在真实设备上运行本组夹具。

1. Live 与首启只允许 48 GiB 临时系统盘可写。另接 USB GPT 的 NTFS/FAT、
   NVMe MBR 的 exFAT、未初始化 virtio 三个只读映像。检查 QMP 媒体和
   `storage-*-hashes.json` 读回全盘哈希。
2. joined 验证内置 ext4 与 USB 分离、合成互传文件、真实短视频编码路径、
   私有缓存和文件 SHA、设备号及空间差。普通用户登录后校验 NTFS 与 FAT
   的 UDisks 只读挂载及原文件。核查 `storage-readonly.json`。
3. cut 在第一块数据写入、待完成记录落盘后终止这台专用 QEMU。absent 拔除数据盘，
   核对首选和原件。returned 改经 SATA 重接，验证弹性盘符、无半成品、
   可重试、撤销后仍保留数据。这里模拟客户机断电，不等同实盘掉电或介质故障。
4. 此脚本尚未在本机执行。需关注发行版实际 UDisks、NTFS 和授权行为、SATA 总线顺序、
   自动启动时序、2 GiB 及非 amd64、真实 BitLocker 和真实休眠盘。不得拿模拟结果替代实机。

## 跨版本补验

在一次性 VM 中从 C04 和合法 26.4.5+ 旧槽分别准备个人文件、已有加入配置、原始下载目录和应用状态。
升级后验证不会静默授权旧目录，手动授权后在副盘新增下载与录屏，在主目录新增文档并修改偏好。
分别演练新槽、回滚旧槽、再升级，核对账户、OOBE、原件与新增内容的哈希、权限、所有者、
目录、首选和撤销状态。旧槽应忽略新的 `.config/ming-os/storage-policy-v1.json`，
保留 `.config/ming-os/personal-storage.json` 和独立卷文件，不能擅自复原旧快照。
另覆盖副盘缺席和迁移记录未完成。若旧应用不理解格式，禁止将原件只保存在新格式中。
