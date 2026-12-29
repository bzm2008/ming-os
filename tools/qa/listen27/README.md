# 听岚与官方 Jellyfin 的隔离互操作验收

本目录只提供待运行的验收脚本。工作流在 `bzm2008/ming-os` 的 `codex/ming-os-27-release` 分支上，且仅在 `tools/qa/listen27/library-request` 改变时触发。请求格式为单行 `library NN`，NN 是两个十进制数字，结尾一个 LF。提交脚本时不附带请求。

## 固定来源

[Jellyfin 官方容器说明](https://jellyfin.org/docs/general/installation/container/)指定了 `jellyfin/jellyfin`。[Docker Hub 10.11.5 标签元数据](https://hub.docker.com/v2/repositories/jellyfin/jellyfin/tags/10.11.5)提供以下摘要。实际只按 Linux amd64 子清单摘要拉取一次，不追踪可变标签。

- 多架构索引为 `sha256:6d819e9ab067efcf712993b23455cc100ee5585919bb297ea5a109ac00cb626e`。
- Linux amd64 为 `sha256:6c78d98d1a5d7a2516a4cc2cbfdbd7de7b14426437cad4fc899f319081f2c6d8`。

版本对应听岚适配器依据的公开 API。复核可参见 10.11.5 的 [Startup](https://github.com/jellyfin/jellyfin/blob/v10.11.5/Jellyfin.Api/Controllers/StartupController.cs)、[Users](https://github.com/jellyfin/jellyfin/blob/v10.11.5/Jellyfin.Api/Controllers/UserController.cs)、[Library](https://github.com/jellyfin/jellyfin/blob/v10.11.5/Jellyfin.Api/Controllers/LibraryStructureController.cs)、[Quick Connect](https://github.com/jellyfin/jellyfin/blob/v10.11.5/Jellyfin.Api/Controllers/QuickConnectController.cs)、[Items](https://github.com/jellyfin/jellyfin/blob/v10.11.5/Jellyfin.Api/Controllers/ItemsController.cs)、[Audio](https://github.com/jellyfin/jellyfin/blob/v10.11.5/Jellyfin.Api/Controllers/AudioController.cs) 和 [Devices](https://github.com/jellyfin/jellyfin/blob/v10.11.5/Jellyfin.Api/Controllers/DevicesController.cs)。

## 测试边界

- GitHub 官方临时 Linux 运行机准备 Node 24，按上游 SHA-256 核验并构建 CoCo 源码。运行期指定 `--pull=never`。服务器在 Docker `none` 网络，客户端通过第二个同镜像容器共享其回环。客户端检查网络接口。无端口发布、外部网络、宿主目录挂载、套接字或账户注入，两个容器均非 root、无额外能力，根目录只读。服务端设置、数据库、凭据、缓存与媒体全部在 tmpfs。
- 服务端仅接收现场生成的一段 2 秒、单频、无旋律的 88,244 字节 WAV。客户端仅接收 Node、导出源码及验证器。关闭库的联网元数据提供者和远程访问。仅对明确未初始化的空实例走首次设置，以临时管理员创建唯一曲库和普通用户。普通用户通过正规授权接口批准由听岚发起的配对。管理员只用于实例管理和撤销设备。
- 同一网络内的临时 HTTPS 反向代理转发到回环上的真实 Jellyfin。先验证不受信证书拒绝连接，再仅在验证进程信任一次性证书。TLS 不延伸至同一回环内的服务器 HTTP 端口。认证、曲库结果、原始音频及撤销后的 401 均来自官方服务。仅重定向与断线两项由传输层故障注入。无合成成功响应、无假令牌、无外部音乐平台。
- 验证生产 `jellyfin.cjs`、CoCo SQLite、联合检索和混合队列。分两次 Range 读取分别校验文件头、全部 PCM、HTTP 206 和 Content-Range。拒绝未授权流播放，验证撤销播放权限、手动恢复、删除测试设备、真实 401、失效会话拒绝、重新配对和真实 204 注销。
- 仅上传 `receipt.json`。回执按固定顺序校验检查名、结果与状态码，拒绝额外字段。失败时仅报告已有检查、首个未通过步骤和最近一次真实 HTTP 状态，该状态可能来自上一步。服务器无 Docker 日志，客户端 stderr 不回传，临时容器和构建目录随作业清理。基础环境或校验失败可能没有回执，这种情况不能判定通过。
- 此项不涉及图形界面、真实私人账户、其他平台、物理扬声器、公开服务或端到端公网 TLS。既有 `ming/test/providers-probe.cjs` 仍用于 Electron 界面及合成服务验证，两条证据分开记录。

本地仅做离线检查，可在仓库根目录运行 `python3 -IB tests/test_listen_provider27.py`、`node --check tools/qa/listen27/verify.cjs` 和 `bash -n tools/qa/listen27/run.sh`。这些检查不代表服务端已联通。

## 启动诊断

首次运行 `52547808555` 仅通过回环隔离检查，未取得 HTTP 响应。原先 `/config` 256 MiB、`/cache` 128 MiB 均低于 [10.11.5 StorageHelper](https://github.com/jellyfin/jellyfin/blob/v10.11.5/Jellyfin.Server.Implementations/StorageHelpers/StorageHelper.cs) 启动时检查的 2,147,483,647 字节可用空间。服务端现为这两个 tmpfs 各设 3 GiB 上限，容器整体内存限制为 3584 MiB，不预写或填满挂载。普通用户先校验身份、挂载路径、写入和真实可用空间，再执行同一官方服务器。客户端仍在独立容器中，仅共享回环网络。

[SetupServer](https://github.com/jellyfin/jellyfin/blob/v10.11.5/Jellyfin.Server/ServerSetupApp/SetupServer.cs) 在迁移结束前也能返回版本号。最多等待约 60 秒，确认首次设置配置 GET 可读后才提交配置。回执的 `startup` 区分未连接、超时、临时启动页、版本错误、非空实例及就绪状态。清理前额外用最多两次各 4 秒的检查，向 CI 控制台输出固定的容器退出原因或 8096 监听枚举。不读取服务器日志、不导出监听地址和配置。
