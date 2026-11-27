# Ming Android 客户端

在 Android 应用中点击「登录 SCA」，打开主站授权页并确认设备授权。应用自动发现同一账户的 IM 工作区，登录后可新建或切换会话。使用 Android Keystore 加密保存在本机的 SCA 登录令牌，IM 短票据只保留在内存，在到期前自动续期。

登录后会读取主站 `software-auto/v1/usage` 的当前套餐和额度，在会话列表上方显示进度条。可以点击「刷新用量」重新读取，额度统计不可用时仍保留对话功能。

客户端使用 `Authorization: Bearer` 连接会话。重连时按 `since_seq` 补齐历史，通过 `client_msg_id` 幂等发送消息。桌面运行事件会更新流式回复、审批提示和停止按钮。

## 构建

需要 Android SDK、JDK 17 和 Gradle 8.9。项目没有把 SDK 或凭据提交到仓库。

```bash
gradle -p apps/ming-agent/android :app:assembleDebug
```

旧版本预置 HTTPS `hub_url` 和 `access_token` 的安装仍可打开原会话。退出旧会话后可直接使用 SCA 登录。SCA 主站需要配置对应 IM Hub，并与 Worker 使用同一票据签名密钥。
