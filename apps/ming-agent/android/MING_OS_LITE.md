# Ming OS Lite Android 本机环境

Android 默认继续连接远程主机。菜单中的「本机运行 · Ming OS Lite」打开独立的须知与组件管理页，不修改会话、主机选择、SCA 凭据或待发送消息。

用户阅读到底并勾选后，点击「同意并检查安装组件」保存当前版本的须知确认并检查组件。清单验签通过后，另行展示下载大小和所需空间，由用户点击「下载并安装」开始下载。没有组件地址或发布公钥时明确显示尚未发布。

## 本机执行

已实现 Debian 13 ARM64 用户空间、Node 22.19.0 与 Pi SDK。PRoot 及 loader 通过 APK 的原生库目录安装，避免 Android 禁止从可写应用目录直接执行程序的限制。Linux 共享 Android 内核，工作区和 Pi 会话分别绑定到应用私有目录。

验证启动后，用户主动切换到「手机本机」。新启动应用仍使用远程主机。运行中的本机任务必须先停止或完成，再返回远程。本机对话和远程对话分别保留，菜单保留账户、模型、用量与返回远程入口，云端工作区操作在本机模式收起。

本机 Pi 使用独立持久会话，开放 `list_files`、`read_file`、`write_file`，仅访问当前身份的工作区。文本读写上限 64 KiB，写入逐次确认。保存的文件可从「账户与设置 → 查看手机本机文件」打开分享菜单，另存到用户选择的位置。云端附件、桌面工具、连接器和 Office 生成工具尚未接入本机路径。

Pi 通过随机密钥的回环 HTTP 网关请求模型，再以标准输入输出协议委托 Android 原生进程访问 SCA `software-auto/v1/chat/completions`。SCA 令牌留在 Android 原生进程，每次模型请求都有独立的幂等请求 ID。停止取消在途模型请求，保留已收到的文字，下轮可继续发送。流式消息历史合并后异步写入，结束、停止与正常关闭时刷新。

PRoot 提供兼容执行环境。文件工具的路径校验和受限 Pi 配置构成当前访问约束，系统没有把 PRoot 声明为可执行任意不可信代码的安全隔离层。

普通开发构建的组件下载地址为空，页面显示尚未发布。独立 Lite 预览包通过构建参数配置签名频道并打入原生启动器。真实设备的锁屏、后台存活和功耗尚待验收。

## 构建配置

通过 Gradle 属性 `mingLiteManifestUrl` 配置组件频道，地址必须为无凭据的 HTTPS。默认复用应用 OTA 的 Ed25519 发布公钥，也可以通过 `mingLitePublicKey` 覆盖，格式为 Base64 编码的 SPKI。默认组件地址为空，不请求假定的下载地址。

Python 3.9+、Node/npm 和 Python `lief` 用于下载校验和调整 ELF 依赖，所有输出放在指定外部目录。

```sh
python3 runtime/build_runtime.py --output /path/to/build --cache /path/to/cache
./gradlew :app:assembleDebug -PmingLiteJniDirectory=/path/to/build/jniLibs
```

上面的命令从本 Android 工程目录执行。构建器固定 Debian 层、Node 与 Termux 组件的 SHA-256，使用包锁安装 Pi，输出 ARM64 ZIP、原生库、版权文本和 `build-report.json`。中断下载留在临时文件，只有哈希正确时才写入缓存。第三方版权文件保留在根文件系统中，对应源码由 `collect_sources.py` 单独收集，发布目录必须同时包含源码包。

正式分发时，用既有签名工具契约生成独立频道，命令会重新核对 ZIP 的完整哈希和大小。私钥仅从本机文件读取，不写入产物。

```sh
MING_TEA_RELEASE_SIGNING_KEY_FILE=/private/key.pem node ../bin/create-lite-manifest.mjs \
  /path/to/build/build-report.json /path/to/build/ming-os-lite-0.1.0-preview-arm64-v8a.zip \
  https://distribution.example/runtime.zip /path/to/build/latest.json
```

示例域名需要替换为实际的匿名 HTTPS 组件地址。公共发布和应用签名配置完成后，再在 APK 构建中传入对应的频道与公钥。

签名复用 `apps/ming-agent/lib/release-manifest.mjs` 的 `signReleaseManifest`。清单中的 `manifest_signature` 签署其余字段的 canonical JSON，格式与铭荼现有发布签名一致。

```json
{
  "schema": 1,
  "id": "ming-os-lite",
  "base": "debian-13",
  "version": "0.1.0-preview",
  "platforms": {
    "arm64-v8a": {
      "url": "https://example.invalid/ming-os-lite.zip",
      "size": 123,
      "unpackedSize": 456,
      "sha256": "64 个小写十六进制字符"
    }
  },
  "manifest_signature": "Ed25519 Base64URL 签名"
}
```

这里的示例域名和数值用于说明格式，不能作为发布清单。安装前重新获取和验证清单，全部字段与用户确认的版本一致后才下载。安装器限制压缩包最多 2 GiB、展开文件最多 8 GiB，并预留 128 MiB 空间。

## 组件 ZIP 布局

ZIP 内含 `rootfs/` 下的普通文件与目录，以及 `ming-lite-files.json` 文件索引。`unpackedSize` 是所有普通文件的字节总和，不计索引。目录条目可以省略，顶层 `rootfs/` 自身无需条目。

```json
{
  "executables": ["rootfs/usr/bin/node", "rootfs/usr/bin/dash"],
  "symlinks": {
    "rootfs/bin": "usr/bin",
    "rootfs/usr/bin/sh": "dash"
  }
}
```

文件索引记录可执行权限与符号链接。符号链接在所有普通文件解压后创建，绝对 Linux 目标转换为根目录内的相对目标，防止触及 Android 宿主路径。拒绝路径穿越、重复文件、越界链接与链接目录冲突。必须含有 `ID=ming-os-lite` 的 `etc/os-release`、`usr/bin/node`、`opt/ming-agent/bin/launch.mjs` 和 `opt/ming-agent/bin/lite.mjs`。

下载与临时解压目录位于应用 `noBackupFilesDir/ming-os-lite`。安装成功后使用独立不可变版本目录，原子更新 `active.json`。取消或失败清理本次临时文件，旧版本和工作区保留。当前不自动清理旧版本。用户点击启动按钮后先验证 Linux，再进入本机对话。

须知版本为 `2026-12-12.1`。确认记录存储于应用私有首选项，包含版本和确认时间。同一版本的须知无需重复阅读，每次检查和安装仍由用户点击触发。组件检查和安装均拒绝缺失或过期的须知版本。应用更新和 Lite 清单共用 Bouncy Castle 的 Ed25519 轻量验签实现，严格读取 RFC 8410 SPKI 公钥，不依赖 Android 默认 JCA Provider。

## 2026-12-12 验证

Debug APK 与测试 APK 构建通过。28 项 JVM 单元测试通过，其中 11 项针对 Lite 须知、签名、设备架构、解压大小、路径穿越、符号链接、取消和重试安装。9 项 Node 测试验证真实 Pi 工具循环、分片中文、批准与拒绝、越界路径、符号链接、取消和断流后继续，以及发布清单绑定。6 项 Python 测试验证下载中断、缓存恢复、包路径与版本校验，另有 12 项现有运行时和 Android 依赖回归通过。

Android 15 ARM64 模拟器的真实组件测试使用约 123 MiB ZIP、约 427 MiB 普通文件内容，实际启动 Debian、Node 与 Pi。通过 Android 原生模型桥接完成纯工具首轮、用户批准保存中文文件、工具结果回传和第二轮回复，并验证停止后继续、重启后的 Pi 上下文与聊天历史、跨账号隔离。模型上游使用隔离的 MockWebServer，没有调用真实计费账户。测试使用私有目录注入组件，公共 HTTPS 下载频道尚待验收。

另外 10 项 Android 仪器测试覆盖须知、菜单、存储、聊天、图库、账户和断线恢复。真实组件测试必须显式传入 `mingLiteArchive` 及同目录 `build-report.json`，缺少时会跳过，不能算作 Linux 运行通过。

没有发布应用 OTA。公共签名下载、真机安装、真实 SCA、后台存活与功耗尚未验收。

## 2026-12-13 分发验证

新增 `runtime/collect_sources.py`。它读取构建中 Debian 的 dpkg 状态，保留源包的 epoch、显式源版本与二进制版本对应关系，从 Debian Snapshot 收集 55 个实际源包的 `.dsc` 与源压缩包，校验 `.dsc` 的 SHA-256 表。另外固定收集 Termux 构建仓库、PRoot、talloc、shmem 与 Node 源码。全部成功才写入 `sources.json`，可复用已完成的下载。运行 ZIP 中保留铭荼 JS、npm 源码及许可证。

```sh
python3 runtime/collect_sources.py --output /path/to/build --cache /path/to/cache
MING_TEA_RELEASE_SIGNING_KEY_FILE=/private/key.pem python3 runtime/prepare_distribution.py \
  --build /path/to/build --destination /path/to/new-release \
  --base-url https://your-distribution-host/immutable-release
```

`prepare_distribution.py` 重新校验运行包、全部源码及其所属构建，输出源码压缩包、签名 `latest.json` 和 `SHA256SUMS`。源码的地址、大小和哈希也写入签名。输出目录必须是新的目录。命令只准备本地文件，上传地址须由发行方预先确定。

仓库根目录可调用 Android 打包入口。Lite 频道配置后，Gradle 会在构建时拒绝缺失公钥或四个 ARM64 原生启动库的配置。普通远程客户端构建可不传 Lite 参数。

```sh
MING_TEA_ANDROID_PREVIEW=1 MING_LITE_BUILD_DIR=/path/to/build \
MING_LITE_MANIFEST_URL=https://your-distribution-host/immutable-release/latest.json \
  bash apps/ming-agent/bin/package-android.sh 26.4.5-lite-preview 2640501 /path/to/apks
```

`MING_TEA_ANDROID_PREVIEW=1` 显式产生 debug 证书签署的预览包。发行构建须沿用四项 `MING_TEA_ANDROID_*` 签名环境变量。预览 APK 的独立组件频道不会自动修改现有应用 OTA 清单。

30 项 JVM 单元测试通过，新增 RFC 8032 官方向量、错误算法及签名篡改验证。12 项 Android 仪器测试全部通过，新增真实 HTTPS 下载与 Ed25519 验签，检查同意前不联网、检查后不下载、安装前清单变化、损坏包和旧版保留。实际 Debian/Node/Pi 工具往返再次通过，模型上游仍使用隔离 MockWebServer。10 项 Python 与 9 项 Node 测试通过。

公共频道有单独的显式仪器验收。APK 必须使用对应频道、公钥、原生库构建，测试从正常须知页开始，确认下载后经系统 TLS 下载完整组件，再通过启动按钮验证 Linux。未传 `mingLitePublicInstall=true` 会跳过，不能算作公共下载安装通过。

```sh
adb shell am instrument -w -e class systems.ming.assistant.MingLitePublishedChannelTest \
  -e mingLitePublicInstall true systems.ming.assistant.test/androidx.test.runner.AndroidJUnitRunner
```

## 2026-12-13 公网预览验收结果

独立预览已发布至 [Ming OS Lite 0.1.0 preview](https://github.com/bzm2008/ming-os/releases/tag/ming-os-lite-v0.1.0-preview)。9 个发布文件的 GitHub SHA-256 与本地完整文件一致。匿名 HTTPS 获取的 `latest.json` 与本地签名清单逐字节一致。

`26.4.5-lite-preview` APK 在 Android 15 ARM64 模拟器上通过显式公共频道测试，结果为 `OK (1 test)`，耗时 80.03 秒。从正常须知页阅读并同意，先检查签名清单，再确认下载。应用通过系统 TLS 获取完整 128,942,789 字节运行包，完成 SHA-256、解压大小与文件路径校验后激活新目录，并由「验证并使用手机本机」实际启动 Linux/Node。检查阶段未改变活动环境，安装和启动未改变远程账户首选项。随后强制停止并重新打开主界面，显示主对话，未自动进入本机模式。该预览 APK 的须知与入口回归另有 3 项通过。

APK 使用 debug 开发证书，版本代码为 2640501。Release 标签指向既有公共 master，准确的本次 Android 源码随 `ming-os-lite-0.1.0-preview-android-sources.tar.gz` 分发。运行包中的铭荼 JS/npm 与单独的上游源码包共同提供运行时源码。

运行包 SHA-256 为 `d8d441507447320a5bb386e5f37185245c61188a381dffd14ae9c0c7f941d230`。安装需要约 678 MiB 额外可用空间，当前不自动删除之前已安装的版本。

真实 Pi 的工具调用、批准写入、第二轮模型回复、停止后继续、进程重启后的历史与账户隔离在独立模拟上游中通过。真实计费 SCA 调用、物理手机安装、锁屏后台存活与功耗仍待验收。当前本机能力包含文件列出、文本读取与逐次批准写入，附件、Office、连接器尚未接入此路径。

本机全仓 `pytest -q` 因 GTK/PPT/Playwright 依赖、既有测试收集冲突和非 UTF-8 doctest 文件在收集阶段失败。Lite 专项 Python 10 项通过，Android JVM 30 项通过，Android 仪器 12 项通过，公共频道另 1 项通过，Node worker 与清单共 9 项通过。
