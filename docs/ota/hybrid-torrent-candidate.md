# OTA 混合种子下载候选（隔离分支）

基于已正式发布的 27.0.1，未改旧镜像、现有签名清单、生产服务或正式 OTA 分发。正式镜像仍为 [52952548523](https://github.com/bzm2008/ming-os/actions/runs/52952548523)，源码 5669ed59e2f33d0004cc076e3dfb1892e824be9c，1,860,415,488 字节、SHA-256 74a9bfc511672c4a1f457c110466296eb2d8fb400d71764c163d816ff2652d0a。该候选需要未来系统按原发布门槛正式交付，旧装机不会自动出现新功能。

## 用户入口和退出

- 默认关闭。在普通用户更新页，**仅已确认且可安全进行的大版本更新**可选择「种子加速（可选）」及 64/128/256/512 KiB/s 上传限速。这是当前前台选择，不是持久自动做种设置。
- 命令行：`ming-update download --p2p-upload-kib 128`；可带既有显示清单的 `--sha256 <manifest SHA256>`。范围 1–1024 KiB/s，0 不是无限速选择。普通 `ming-update download`、root/apply 自动任务和 patch/minor APT 路径不打开 P2P。
- 在下载期间可能与其他参与者共享已校验分片、暴露网络 IP。完成后 aria2 不做种；显式取消或关闭设置窗口停止前台传输，保留可续传进度，不触发安装。已有 HTTP 代理配置时放弃 P2P，不更改任何代理或网络设置。
- 成功下载还要检查整个 ISO SHA-256。页面显示「安装已下载更新」，需要第二次明确点击并走原有管理员授权。下载完成的回调不会安装、写引导或重启。
- `apply --manifest <path> --sha256 <digest> --reuse-user-download` 仅允许 pkexec 明确授权的普通用户与刚刚确认的 major 清单。root 再通过原有新鲜清单核验，限定实际 `PKEXEC_UID` 的标准 HOME/cache、签名决定的 basename、文件身份、大小、UID 和 SHA-256，逐级从无符号链接的目录 FD 打开，root 私有临时文件复制、完整核验后原子替换下载缓存。不会执行用户 state、种子或 peer parser；其后仍经过原安装保全、A/B、签名/回滚门槛。导入失败不自动安装或改走其他版本。

## 与网页、做种端共用的接口

现有已签 ISO 清单仍为唯一发行授权。未来可提供不改变该清单的独立签名补充描述符。仅允许 HTTPS URL：

- `https://downloads.sca-hub.cn/ota/<ISO SHA-256>.torrent.json`
- `https://downloads.sca-hub.cn/ota/<ISO SHA-256>.torrent`

描述符包含：
```json
{
  "schema_version": 1,
  "iso_sha256": "<64 lowercase hex>",
  "size": 1860415488,
  "filename": "ming-os-27.0.1-amd64.iso",
  "torrent_sha256": "<64 lowercase hex>",
  "infohash": "<40 lowercase hex>",
  "torrent_url": "https://downloads.sca-hub.cn/ota/<ISO SHA-256>.torrent",
  "trusted_comment": "Ming OS OTA Torrent v1",
  "signature": "<Minisign signature>"
}
```

上述是格式示例，不是已签正式资料。签名使用现有系统OTA发布角色，沿用客户端的精确 `jq 'del(.signature, .minisign_signature)'` 序列化；测试只用一次性本地密钥。验签前拒绝重复JSON键，验后将大小、文件名、ISO摘要、地址、infohash与清单绑定。不存在/签名不符/过期描述符对应不同镜像时，原有 HTTPS/分片路径继续，不信任第三方种子作为更新授权。

标准 BitTorrent v1 单文件 `info`，规范 bencode，piece length 为16 KiB–4 MiB的2次幂，片数和整个文件长度必须吻合。不接受多文件、文件树、路径逃逸、重复键、v2或不受信任的 tracker/webseed。两端约定尚未部署的：
- Native：`https://ming.sca-hub.cn/ota/tracker/announce`
- WebRTC：`wss://ming.sca-hub.cn/ota/tracker/ws`
- webseed：现有清单中的精确 R2 HTTPS 同一 ISO URL。

tracker 固定 Seoul 的 ming 域，仅允上述两条完整端点。R2 ISO 和种子/签名描述符仍固定 downloads 域，两个 TLS 角色不可互换；任何跨域重定向拒绝。tracker 和 webseed 在顶层、infohash 外；普通 BT 与 WebRTC 可共用同一 v1 infohash，但不能仅靠同 hash 互传 TCP 与 WebRTC 数据，需要独立实际双协议做种/桥接节点。本客户端通过原生 aria2 使用 BT 和 HTTPS webseed，不直接实现 WebRTC。临时本地 torrent 仅将已核验的 info 原样保留，并把原生 tracker 与 webseed 通过单进程回环网关转到已验证 HTTPS 目的地（tracker 查询绑定同一 infohash，webseed 严格 Range 读取）；本客户端不向未授权地址下载描述符。网关拒绝重定向、错误 Range 和压缩响应；终止进程时随之关闭。现有 R2 加速、普通 wget 和 Gitee/GitHub 已签分片不变。

## 完整性和续传

种子部分在私有、由 checksum 和 infohash 区分的目录内保存，不将可能稀疏或乱序的 BT 文件交给普通 R2 续传。成功要求实际大小、整个文件 SHA-256（既在 native helper 又在原 shell）后才原子替换缓存并允许下载回执；v1 分片 SHA-1 本身不是发行信任根。停滞/失败只允许把连续从零开始经已签片摘要验证的前缀转交原 downloader，其他情况保留原前缀。取消保留同 infohash 续传控制文件、不自动回落。锁定同一用户缓存，防止两条传输同时改写进度。独立缓存需要额外空间时拒绝加速，不早删用户数据，不缩小 A/B 空间。

## 证据范围与剩余事项

独立 Linux CI 用一次性 Minisign 密钥、本地 TLS、真 aria2 和 libtorrent 测小样内容。正式 27.0.1 镜像没有重新构建或对真实账号安装。即使本候选通过，仍需网页/做种端同时验证真实同 infohash 的双协议数据、线上签名分发及网络负载、完整安装 ISO、旧版升级与实体环境，按原发布验收流程再启用。没有生产密钥、服务端的路由切换、公共 tracker 宣告或长期做种许可。
