# Ming IM Hub

Cloudflare Worker 中转网页端、安卓端和桌面 IM 绑定的会话与附件。

## 协议

网页或客户端先通过 SCA 设备登录取得账户令牌，再调用 `POST /api/ming-agent/auth/im/session` 兑换 5 分钟的 IM 专用票据。兑换响应包含由 SCA 配置的 `hubUrl`，客户端无需填写 Worker 地址或密钥。Worker 只接受该短期票据，Durable Object 命名空间由 SCA 用户 ID 和会话名共同确定。

取得短期票据后，连接 `wss://<worker>/ws?session=<session>&token=<ticket>` 并发送 `hello`。

```json
{"type":"hello","token":"…","since_seq":0}
```

服务端发送 `welcome`、`presence` 和带 `seq` 的 `msg`。文本消息使用幂等的 `client_msg_id`。

```json
{"type":"msg","kind":"text","client_msg_id":"uuid","body":"你好"}
```

断线后使用上次收到的 `seq` 重新发送 `hello`，服务端会补发缺失消息。历史可以通过 `GET /api/history?session=<id>&after=<seq>&limit=200` 查询，HTTP 请求使用 `Authorization: Bearer <token>`。

升级前由旧版 ConversationDO 保存的文字可通过 `GET /api/history/archive?session=<id>&after=<seq>&limit=100` 按原会话 ID 分页读取。版次升级前后的序号各自独立，登录账户只能读取自己的旧记录。共享兼容令牌下的历史仍使用原共享令牌访问。

### 文件附件

- `POST /api/files/<uuid>?session_id=<session>&host_id=<host>` 发送原始文件内容。以 `X-Ming-Filename` 传递 URL 编码后的文件名，以 `Content-Length` 或 `X-Ming-File-Size` 声明长度。单个文件上限 50 MiB。单文件重试使用同一个 UUID，服务端保留最先成功上传的内容。
- 文件回执包含 `id`、`name`、`mimeType`、`size`、`hostId`。消息可附加最多五个 UUID，例如 `"attachments":["<uuid>"]`。服务器将整条消息交给上传时指定的主机。主机离线时消息排队，已同步文件可以继续读取。
- `GET` 与 `HEAD` 使用相同地址，读取支持单个 HTTP 字节范围。签入的用户可省略 `host_id`，上传时使用当前会话主机，读取时按原文件主机确定。桌面 relay 必须显式指定主机，并用 `X-Ming-Host-Key` 提交先前在 `/api/relay/sync` 登记的 `hostKey`。具备服务器签发的 `host_id` 声明的官方主机继续使用自己的短期 SCA 票据。

## IM 绑定

`POST /api/im/bind/start` 接收 `wechat`、`wecom`、`qq` 或 `feishu`。真实平台 provider 没有配置时返回 `503 provider_unavailable`。设置 `MOCK_BINDINGS=true` 只用于隔离测试，会返回带明显测试标记的二维码和账号信息。

桌面登录 SCA 后，在「设置 → IM 助手 → 微信」可以用腾讯 iLink 扫码绑定。微信私聊由在线桌面的 Pi 处理，并经 Hub 同步到同账号的网页端和 Android。微信授权保存在桌面系统密钥环。旧版 Worker 模拟绑定可以通过显式测试地址继续使用。

## 本地验证

```bash
npm test
npx wrangler deploy --dry-run
```

生产部署需在 SCA 配置 `MING_IM_HUB_URL` 与 `MING_IM_SESSION_SECRET`，并在 Worker 配置相同值的 `IM_HUB_SIGNING_SECRET`。`MING_IM_SESSION_SECRET` 应使用随机高熵密钥。`IM_HUB_TOKEN` 用于旧版隔离客户端兼容入口，新客户端使用 SCA 短期票据。

文件功能部署前需在 Worker 所属 Cloudflare 账户建立私有 R2 桶 `ming-im-hub-files`。保持 R2 的公开访问关闭，所有读取经过 Hub 的短期 SCA 票据检查。

网页更新发布时，将正式 Ed25519 发布公钥的 SPKI Base64 填入静态部署产物 `index.html` 的 `ming-release-public-key` meta 标签。设置页会在主站发布清单验签通过且包含 Windows、macOS、Ming OS 三个平台的有效安装包时显示「检查铭荼更新」。

网页和桌面语音输入使用主站的 `POST /api/ming-agent/auth/speech/transcribe`。主站需要配置 `MING_SPEECH_API_KEY`，也可通过 `MING_SPEECH_ENDPOINT` 指向已配置的 HTTPS 音频转写服务。默认模型是 `XingChenAGI/XingChenGSR-V1.0`。桌面通过系统服务调用，网页使用当前 SCA 登录态。音频直接提交给主站，转写结果先进入输入框。
生产主站源站位于首尔腾讯云。Worker 使用 Smart Placement，Durable Object 首次创建时提示部署到亚太东北区（首尔）。Cloudflare Worker 仍在边缘接入客户端，主站业务继续由 SCA 源站提供。本地 `wrangler deploy --dry-run` 用于检查配置，不会发布变更。

## Web 账户与 Android 下载入口

网页使用 SCA 设备授权登录，随后从 `software-auto/v1` 实时读取可选模型与账户用量。账户设置里的用量条按免费层月度次数或付费层人民币额度计算。远程对话入口回到当前 Hub 会话。

Android 下载入口使用同源 `/downloads/ming-assistant.apk`，由 Worker 查询 SCA 的 arm64 最新版发布 API，并将 APK 安全转发给浏览器。转发只接受 `sca-hub.cn/downloads/ming-tea/` 下符合 Android arm64 命名规则的 HTTPS APK。页面会先用 HEAD 检查发布物是否可用。
