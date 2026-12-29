# 27.0 正式候选存储检查点

本地分支 `codex/ming-27-storage` 基于 C04 的 `840c035a`。实现检查点依次为
`90ab6ad3`、`8e3e603f`、`906d5dff`、`c61e9689`。后续功能检查点为 `6971c77e`、`f966ab65`、
`6ad8d1f8`、`5221d8ad`、`e5353ea6`、`ad0ace27`、`fab2df3a`。多盘验收脚本更新至
`1ab425f6` 和 `8c2069b6`。本记录不代表 ISO 或 VM 验收通过。

## 入口与当前边界

- 在「我的存储」侧栏或设置存储页选择「磁盘与保存位置」。安装环境与桌面共用
  `/usr/local/bin/ming-storage-plan inventory` 和无参数管理页。只读发现区分磁盘与卷，
  支持 GPT、MBR、未识别介质、EFI、恢复分区、加密和存储池签名。受保护卷不解锁、不修复。
  NTFS 无可靠休眠或脏标志时明确提示未知。已挂载卷沿用原有权限。已有可写的 Windows 挂载在磁盘页、
  文件侧栏入口仅预览目录名称与大小，不跟随链接，不跨挂载点。目录读取要求可用 O_NOATIME，
  权限不足则明确拒绝。该界面不撤销系统内其他程序已有的写权限。
- 未挂载卷只在确认后通过 UDisks 申请只读。明确指定 ntfs 驱动及 norecover，
  ext3/ext4 加 noload。系统配置卷、挂载选项不受支持、身份或结果变化时拒绝继续。
  已挂载 XFS 可以加入，当前不为未挂载 XFS 发起日志回放。
  参考 [UDisks 2.10.1 选项](https://github.com/storaged-project/udisks/blob/udisks-2.10.1/data/builtin_mount_options.conf)
  和 [Filesystem.Mount](https://storaged.org/doc/udisks2-api/latest/gdbus-org.freedesktop.UDisks2.Filesystem.html)。
- 策略默认关闭。用户先加入已挂载的内置 ext4/XFS 私有目录，再授权自动保存，可设首选、撤销或关闭。
  授权时创建只含随机目录标识的 `.ming-storage-id`，与 UUID、目录 inode 和本次挂载号联合检查。
  该标识用于防止误认重建目录，不验证介质的物理真伪，不能识别逐位克隆的同一磁盘。
  旧实验版只有 inode 的授权不自动续用，移除个人目录时同时撤销自动授权。
  当授权盘离线或容量不足时停止自动分配，提示用户重新连接、改选或关闭策略。
  `ming-storage-plan status` 给出预计位置与离线数量。每盘至少保留总量 10% 与 512 MiB 中较大者。
  通过旋转介质标志估计速度，读取可用的 ATA SMART 状态，缺测时不宣称健康。
  设备加密、逻辑卷和来源不明设备暂不参与自动写入。不移动系统包、Wine 前缀、凭据或应用数据库。
- 已接入铭录录屏、截图与剪辑中间文件、互传保存对话框、相册 PNG 导出以及受信 Wine 安装包下载缓存。
  相册与互传保留另选位置。保存前重新核实建议目录。下载器对未知总长度的受控缓存写入也逐块检查水位。
  FFmpeg 中间文件按可用空间限量，工作目录随本次导出清理。异常退出后可能留有隐藏暂存文件。
  转存支持单个非隐藏个人普通文件，私有副本原子发布，原文件保留且不会自动释放原盘占用。
  不迁移扩展属性、执行权限、硬链接和隐藏目录。复制中断后先核实目标、清除记录，再手动重试，
  不自动覆盖同名文件。暂未自动挂载离线盘，重启时需由系统或用户按原有方式重新挂载。
- 若蘅采用 [Firefox AutoConfig](https://support.mozilla.org/en-US/kb/customizing-firefox-using-autoconfig)
  固定只读模板与 [XDG Documents.AddFull](https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.Documents.html)
  版本 4 目录导出。普通用户启动器只向模板提供数字用户号和十六进制临时目录号，
  不对其他应用授权，不持久导出，不改扩展、账户、Firefox 用户配置或全局 XDG 目录。
  模板设置 `browser.download.folderList`、`browser.download.dir` 和 `browser.download.useDownloadDir`
  的默认值，手工偏好和有效的最近保存位置优先。集成 04 的双固件实测显示，系统
  [文件选择器 1.20.3](https://github.com/flatpak/xdg-desktop-portal/blob/1.20.3/src/file-chooser.c#L180-L189)
  把目录文档也转换成父目录。已导出的 FUSE 目录明确可用时，宿主 ESR 默认将相同的
  FUSE 路径直接交给 [GTK 保存窗口](https://github.com/mozilla-firefox/firefox/blob/main/widget/gtk/nsFilePicker.cpp#L682-L715)，
  保留 Documents 目录约束，不动内容进程沙盒、企业策略、其他应用和全局门户设置。
  容器、显式要求门户的环境、指定过浏览器保存路径的用户沿用自己的选择。
  开启后可见保存确认，避免
  [Firefox 下载目录失效时的回退](https://github.com/mozilla-firefox/firefox/blob/main/toolkit/components/downloads/DownloadIntegration.sys.mjs)
  导致后台改存其他盘。权限、目录或门户不可用时提示手动选择。
  启动时检测安全余量，浏览器自行管理写入，不能保证超大下载在途中严格维持水位。
  已打开的浏览器按上次启动的选择运行，切换或撤销后应完全退出再启动。门户目录属于本次会话，
  重登后浏览器下载历史可能仍指向失效路径，原文件位于数据盘的 Ming Downloads 目录。
  此机制不接管自定义浏览器启动器、第三方程序、整个 XDG 树或系统应用包。

## Windows 只读检测依据

- [ntfs-3g 源码](https://github.com/tuxera/ntfs-3g/blob/edge/libntfs-3g/volume.c)
  的只读探测会跳过休眠和日志检查，不把 `ntfs-3g.probe --readonly` 成功当作正常关机证据。
  禁止发起读写试挂载、修复、删除休眠文件或开放原始块访问。
- Linux ntfs3 已挂载时，可从[内核 volinfo](https://github.com/torvalds/linux/blob/v6.12/fs/ntfs3/super.c#L433-L456)
  获取挂载时和当前脏标志。只读挂载只检查 hiberfil.sys 普通文件的 4 字节 HIBR/hibr 头，
  不读取内存页，不跟随链接。没有签名不等于正常关机。FUSE 没有对应内核标志时如实标记未知。
  扫描不解锁 BitLocker，不读取 Windows 账户，不对真实硬件作兼容性承诺。

## 验收入口

Mac 仅运行合成夹具和静态检查。以下子集 344 通过，48 跳过，另有 12 个子测试通过。
没有在 Mac 安装、挂载、访问实际介质或启动 CI。

```sh
uv run --offline --no-project --python 3.13 --with pytest python -m pytest -q \
  tests/test_storage*.py tests/test_ming_files.py tests/test_ming_share*.py \
  tests/test_ming_recorder_{backend,capture,color,ui,profiles,project,timeline}.py \
  tests/test_recorder_cadence27.py tests/test_ming_store_{wine,core}.py \
  tests/test_ming_toolbox.py tests/test_ming_tools.py tests/test_ming_browser.py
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
   的 UDisks 只读挂载及原文件。核查 `storage-readonly.json` 的 existing_directory 和
   synthetic_hibr_header。后者只覆盖人工生成的 4096 字节签名夹具。
   `storage-joined.json` 必须记录 directory_bound、photo_sha256 及正数 scratch_bytes。
   `storage-browser-picker.png` 应显示预选 Ming Downloads，测试只按确认键，不输入路径。
   `storage-firefox.json` 要求 tested、firefox_get、secondary_device、original_locations_untouched
   均为 true，核对完整内容 SHA256。重接后另从 SATA 夹具读回同一文件。
3. cut 在第一块数据写入、待完成记录落盘后终止这台专用 QEMU。absent 拔除数据盘，
   核对首选和原件。returned 改经 SATA 重接，验证弹性盘符、无半成品、
   可重试、撤销后仍保留数据。这里模拟客户机断电，不等同实盘掉电或介质故障。
4. `storage-coverage.json` 只允许精确集成 01 源
   `49a7523fac54e09456107caeb4c2c6de1ddf2771` 跳过新增的浏览器、目录绑定、相册、剪辑和休眠签名门。
   这类跳过不能列为已通过。新候选必须包含全部功能及脚本。
5. 此脚本尚未在本机执行。需关注发行版实际 UDisks、NTFS 和授权行为、SATA 总线顺序、
   自动启动时序、2 GiB 及非 amd64、真实 BitLocker 和真实休眠盘。不得拿模拟结果替代实机。

## 跨版本补验

在一次性 VM 中从 C04 和合法 26.4.5+ 旧槽分别准备个人文件、已有加入配置、原始下载目录和应用状态。
升级后验证不会静默授权旧目录，手动授权后在副盘新增下载与录屏，在主目录新增文档并修改偏好。
分别演练新槽、回滚旧槽、再升级，核对账户、OOBE、原件与新增内容的哈希、权限、所有者、
目录、首选和撤销状态。旧槽应忽略新的 `.config/ming-os/storage-policy-v1.json`，
保留 `.config/ming-os/personal-storage.json` 和独立卷文件，不能擅自复原旧快照。
另覆盖副盘缺席和迁移记录未完成。若旧应用不理解格式，禁止将原件只保存在新格式中。
