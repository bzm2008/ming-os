# 商店发行前隔离复验

只允许 `codex/ming-os-27-release` 上的专用 `request.json` 触发。请求格式如下，镜像四个字段依次为原 ISO 任务号、40 位源码提交、64 位 ISO SHA256 和文件字节数。两个测试模式使用完全独立的机器，每次最多两个应用、两项并行。

```json
{"apps":["note-gen","inknote"],"mode":"both","image":"<run> <commit> <sha256> <bytes>","attempt":1}
```

- `fresh` 只接入一张带说明文件的空白只读介质。搜索应用并真实取消一次厂商提示，核对没有授权、安装或写入交易记录。重新开机进入详情页，确认正版来源、用户授权和依赖预览，再执行新装。
- `upgrade` 只接入旧版官方 DEB。实际走本地安装、预览和授权，离线打开并尝试正常关闭。重启后在更新页取消一次并复核旧版不变，再重启点击更新和授权。
- 两种模式均只在商店实际提交阶段使用受限网络。PKEXEC 请求被领取后放行 TLS，仅允许经校验的 GitHub 两个主机，下载后断开。网卡总收包量只作为下限佐证。真正的对象身份由原商店及已锁定的 SHA256、版本、桌面文件与 ELF 读回共同核对。
- 依赖只按当前 ISO 的 Debian 已签名索引预取，核对有效期和每个缓存包。不预装，不添加源，要求待安装集合、版本、签名来源、额外下载量和界面一致。升级不允许计划外包变更。
- 最后单独断网冷启动打开新版，再次重启走商店卸载。检查整个 dpkg 集合、原有系统策略、真实祖先目录、合成文档和可识别的应用配置样本。没有产生可比配置、无法证实 WebKit 限制或关闭后仍驻留时，完整验收保持未通过。未接受协议、登录或验证业务功能。

候选和历史审核收据必须仍可在 Actions 读取，过期、漂移或缺失即拒绝。最终仅保留 `ming27-desktop-store-<app>-<mode>/store-report.json`，不留厂商二进制、动态地址、凭据、配置文件内容或截图。所有测试结果维持 `release_hold`，单独提交评审。

## 第二组

可分别选择 `noteboard`、`handy`、`vibe`。Handy 的 0.10.2 对照才要求 libopenblas0。两个版本都核验 GTK Layer Shell、OpenSSL 和指示器提供关系。Vibe 必须满足 ffmpeg 和 libxdo-dev，已安装的包仍须读回。NoteBoard 的包名为 note-board。所有用例保持 QEMU 设备白名单，同时拒绝客户机出现可采集音频的设备。Handy 和 Vibe 仅观察离线初始窗口，无麦克风、模型下载、语音输入或业务能力验收。

## 08 单次 WebKit 启动上下文对照

默认不启用。显式试验只允许精确的 08 镜像、原始 WebKitGTK 4.1 包、单款 InkNote 或 NoteBoard、全新安装。下面的请求只用于隔离验证，可单独将应用 ID 换成 `noteboard`。

```json
{"apps":["inknote"],"mode":"fresh","image":"52569625288 092539f6a3904f67ba675ebd07f9fc729505e098 2249a3cb7b83e3553c7a62168330b3ee394f542722c0df8d0a7fcb85f747810b 1873037312","attempt":1,"explicit_context_experiment":true}
```

商店原安装、取消和卸载授权流程不变。仅在断网冷启动的 `reopen` 阶段，使用本次 [GIO AppLaunchContext](https://docs.gtk.org/gio/class.AppLaunchContext.html) 清除禁用沙盒的变量，并设置 `WEBKIT_FORCE_SANDBOX=1`。不改父进程环境、用户配置、厂商包、系统策略或启动命令。失败时不重试普通方式，不读回或保存环境原文。

独立判断要求真实可见窗口、进程归属、WebKitWebProcess 数量大于零、每个已观测渲染器 Seccomp=2 和 NoNewPrivs=1、正常退出、文件与配置保留及完整卸载。只有全部门槛通过才记录 `experiment_passed=true` 和 `stage=context-verified`。普通 `passed`、`product_verified` 和 `release_approved` 始终为 false。CI 按已验证请求选择独立验收，绿色试验不代表原生默认启动已获准入。历史对照 52574487329 和 52574574338 的原结论保留。

## 集成 16 控制中心主动退出专项

默认关闭。仅接受集成 16 固定镜像与指定的 NoteGen 0.42.0 → 0.43.0、Vibe 3.3.8 → 3.4.0 两组包。可单选一款或一个模式，不能叠加 08 的启动上下文实验。下列示例同时选择新装及升级。

```json
{"apps":["note-gen","vibe"],"mode":"both","image":"52700667508 5621d4db7bcd28d08541cdaf51802ac963af27ee e55e952d6e59c9748ab63e5ecaced4a925662fff589883e84496e5b19567c147 1882220544","attempt":26,"desktop_gtk_quit":true}
```

- 保留 52690082905 的四份对照结果。沿用原商店、原 WebKit 启动策略和关窗后的 8 秒及 11 秒观察。新装只在新版 `reopen` 检查，升级还要在旧版 `old` 检查。两阶段均无网卡、麦克风或摄像头。只有安装或更新阶段沿用原有受限下载。
- 只在稳定窗口已关闭且原进程仍单独驻留时尝试。须先确认已安装版本和 ELF、同一进程出生时间、所有已观测 WebKit 渲染器隔离、可信 Shell 和活动未锁定会话。只读复核唯一匹配的 SNI 注册和可用的一级退出项，按应用标题和实际包名一并核对 NoteGen 的品牌退出命令，随后通过原 Shell 的 GTK 无障碍控件依次操作「控制中心 → 后台应用 → 对应应用的菜单 → 退出」。每步重新核对，失败不重试、不直接发菜单事件、不强退。不会操作厂商窗口中的协议、账户或业务控件。
- `old` 和 `reopen` 分别记录 `tray_action_taken`、`tray_exit_verified`，保留原始 `guest.residual_processes`。点击后须确认原注册与连接消失、应用及跟踪到的子进程清空，持续至少 2 秒且至少 3 次观测。进程被回收后无法追溯其退出码。失败时仅保留固定的 `tray_*` 阶段标记和计数，不记录窗口文本、进程号、菜单原文或地址。
- 专项工作流只依据独立的 `tray_exit_passed` 和全轮真实交易、取消、配置保留、卸载、安全检查及逐阶段退出证据判定。若关窗后驻留，原 `normal_exit=false`、`passed=false` 和 `stage=partial` 不变。始终保留 `release_hold=true`，不增加准入数，不代表业务可用。
