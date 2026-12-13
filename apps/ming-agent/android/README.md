# Ming Android 客户端

在 Android 应用中点击「登录 SCA」，打开主站授权页并确认设备授权。应用自动发现同一账户的 IM 工作区，登录后可新建或切换会话。使用 Android Keystore 加密保存在本机的 SCA 登录令牌，IM 短票据只保留在内存，在到期前自动续期。

登录后会读取主站 `software-auto/v1/usage` 的当前套餐和额度，在会话列表上方显示进度条。可以点击「刷新用量」重新读取，额度统计不可用时仍保留对话功能。

客户端使用 `Authorization: Bearer` 连接会话。重连时按 `since_seq` 补齐历史，通过 `client_msg_id` 幂等发送消息。桌面运行事件会更新流式回复、审批提示和停止按钮。

手机默认使用远程主机。菜单中的「本机运行 · Ming OS Lite」在阅读须知并同意后检查组件，再单独确认下载。已实现 Debian 13 ARM64、APK 内原生 PRoot 启动器、手机本机 Pi 与 Android 原生 SCA 请求桥接。独立 `26.4.5-lite-preview` 预览包已接通公共签名组件频道，并在 Android 15 ARM64 模拟器上通过正常页面的公网下载安装及 Linux 启动验收。普通未配置组件频道的构建仍显示尚未发布。当前本机工具支持工作区文件列表、文本读取与经审批的文本保存，模型依然使用 SCA。组件格式、构建和验证范围见 [Ming OS Lite](MING_OS_LITE.md)。

## 构建与诊断

项目固定使用 Gradle Wrapper 8.9、Android Gradle Plugin 8.7.3、JDK 17 和 Android SDK Platform 35。AGP 8.7.3 默认使用 Build Tools 34.0.0。Wrapper 会按需下载固定版本的 Gradle，首次构建还需要网络访问 Gradle 与 Maven 仓库。项目没有把 SDK 或凭据提交到仓库。

从本目录执行 `./doctor.sh` 可检查 Java、SDK 路径、平台包、Build Tools、AGP 与 Wrapper 版本。可通过 `ANDROID_SDK_ROOT` 或 `ANDROID_HOME` 指定 SDK 位置。

验证分三级，构建成功以实际命令退出码和 APK 文件为准。

| 级别 | 命令 | 能确认的范围 |
| --- | --- | --- |
| L0 | `./gradlew --version` | Wrapper 可运行，并使用固定 Gradle 版本 |
| L1 | `./gradlew :app:tasks --all` | 项目构建脚本、插件和任务配置可加载，不保证 APK 编译或全部依赖已解析 |
| L2 | `./gradlew :app:assembleDebug` | Debug APK 构建完成，产物位于 `app/build/outputs/apk/debug/app-debug.apk` |

项目工具链的版本可用 `./gradlew --version` 与 `./doctor.sh` 核对。L2 构建后可以用 `ls -lh app/build/outputs/apk/debug/app-debug.apk` 检查产物大小。

旧版本预置 HTTPS `hub_url` 和 `access_token` 的安装仍可打开原会话。退出旧会话后可直接使用 SCA 登录。SCA 主站需要配置对应 IM Hub，并与 Worker 使用同一票据签名密钥。
