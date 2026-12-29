# 三款官方 DEB 的验证范围

使用新的 Debian 13 amd64 测试容器及 Ming OS 测试虚拟机。每个应用单独记录。不要上传厂商安装包、下载临时参数、原始应用日志、登录二维码或账号资料。不要给测试环境提供个人资料、账户、密钥和共享目录。厂商要求确认许可时，保留原始提示。启动到许可页只能证明出现了首启窗口。

## 软件源与版本

| 软件 | 2026-12-27 官方来源 | 控制包版本 | 桌面入口 |
| --- | --- | --- | --- |
| 微信 | [Linux 官网](https://linux.weixin.qq.com/) 的 x86_64 DEB，固定网址滚动更新 | wechat 4.1.13.29 | wechat.desktop |
| QQ | [Linux 官网](https://im.qq.com/index/#/linux) 及[公开桌面下载配置](https://qq-web.cdn-go.cn/im.qq.com_new/latest/rainbow/pcConfig.json) 的 Linux.x64DownloadUrl.deb | linuxqq 3.2.36-55723 | qq.desktop |
| 腾讯会议 | [下载中心](https://meeting.tencent.com/download/) 的 Linux / X86_64 DEB，官网查询通道 0300000000 | wemeet 3.26.10.401 | wemeetapp.desktop |

三个包的来源证据为官网 HTTPS 与项目核对的 SHA256。完整地址、字节数及摘要见 [vendor-official.json](../../../assets/ming-store-catalog/vendor-official.json)。腾讯会议公开的 MD5 只用于辅助对照。QQ 官网每次为原始下载路径签发临时地址，仅校验此地址不能证明发行商签名。三款均未验证厂商软件签名。Debian APT 项目另用仓库签名、索引及包哈希校验。

## 只读验包

在无特权且可丢弃的 Linux 运行环境中，使用普通用户运行。备好 Python 3、dpkg-deb、CA 证书及至少 500 MiB 临时空间。省略 `--app` 会顺序检查三款。

```sh
python3 -IB tools/qa/vendor27/probe.py --app qq --require-pins --output vendor.json
```

包或链接变化时保留原始失败结果，先复核官网公开的下载选择、版本、协议和来源。新版本可在独立评审分支同步更换探针输入、发布路径和版本，再省略 `--require-pins` 仅检查候选。经另一独立运行环境核对元数据和完整摘要后才更新目录、单测并重新执行强制校验。不要从失败的下载自动更新受信任摘要，不向镜像站回退。

## 隔离容器验收

仅在全新、可销毁的 Debian 13 amd64 Docker 中运行。依赖和普通用户 vendorfixture 的创建见源码验证工作流。每次仅安装一个已审定包，需显式授权本次容器测试。

```sh
python3 -IB tools/qa/vendor27/run_disposable.py --allow-disposable-install --app qq --output session.json
```

普通用户使用商店控制器创建请求，容器管理员从授权后边界执行请求。实测官方下载、项目校验、依赖安装、包状态读回、桌面文件归属、两次普通用户启动、退出、卸载与 dpkg 审核。只在容器中允许缺少 Ming 桌面导致的两项刷新警告。该步骤未测 GTK 安装按钮、Polkit、实际登录或通讯。Xvfb 下可见的受试包窗口需持续至少 4 秒。不会向弹窗发送确认键。窗口关闭后若进程仍在，仅用临时用户的 SIGTERM 清理其测试程序，并保留退出失败判定。未正常退出、无桌面入口、错误架构、内容更换、依赖失败或桌面刷新异常均须复核。

## 独立 QQ 沙箱复核

若容器无法创建可见 QQ 窗口，保留其失败结果。不要修改沙箱、给容器增权或替换原包。源码验证工作流改用专用的 4 GiB、双核、无网卡、无共享目录 KVM。仅构造临时内存文件系统时联网下载官方包。客户机重新校验 SHA256、架构、版本和包名，调用商店安装核心与卸载流程。两次可见窗口均记录应用所属渲染进程的 NoNewPrivs 与 Seccomp 过滤状态。测试通过只覆盖 Debian 13 客户机内的商店安装核心、图形启动及退出，不能替代 Ming OS 真实授权和系统镜像验收。

## Ming OS 精确镜像的商店图形验收

下述流程另行执行。前面的 Debian 容器、独立 KVM 和本地安装包结果不能代替本节。每款使用全新安装并完成首次设置的可销毁 QEMU/KVM 客户机或同一干净快照，记录 ISO SHA256、源码提交、内存档和测试日期。普通测试账户使用 X11 登录，桌面已运行 Ming Shell、Polkit 授权代理及网络。绝不在 Live 会话、宿主机或私人账户上执行。将本目录的 `check_session.py`、`fixture_user.py`、`launch_vm.py` 随测试工具送入临时客户机，保留原镜像内置的商店、受信目录、系统策略和安装器。

| 商店搜索命令 | 记录用 app 参数 | 核对的包与可见桌面入口 |
| --- | --- | --- |
| `ming-store --search=微信` | `wechat` | `wechat`、`wechat.desktop` |
| `ming-store --search=QQ` | `qq` | `linuxqq`、`qq.desktop` |
| `ming-store --search=腾讯会议` | `tencent-meeting` | `wemeet`、`wemeetapp.desktop` |

在客户机桌面终端进入测试工具目录，选择上表一项。以下示例使用 QQ。每次测试使用新目录，任一步失败立即停止该组并保留失败证据。

```bash
app=qq
case "$app" in
  wechat) query=微信 ;;
  qq) query=QQ ;;
  tencent-meeting) query=腾讯会议 ;;
esac
umask 077
evidence=$(mktemp -d "$HOME/vendor27-$app.XXXXXXXX")
vendor27_check() {
    local phase="$1"
    local previous="${2:-}"
    local args=()
    if [[ -n "$previous" ]]; then
        args=(--previous "$evidence/$previous.json")
    fi
    python3 -IB check_session.py --app "$app" --stage "$phase" "${args[@]}" > "$evidence/$phase.json"
}
if vendor27_check before; then
    ming-store --search="$query" &
fi
```

1. 在搜索结果进入对应产品详情，选择“厂商官方”的 Linux 原生 amd64 版本。核对表中包名、版本与大小。不要选 Wine、第三方重打包、“访问官网”或“使用本地 DEB”。点击“安装”，保留显示厂商主机与 SHA256 说明的确认界面。先点“取消”并确认没有新安装任务，随后再次点击“安装”和“继续授权”。系统出现认证时仅在测试机内直接完成，严禁将口令放入命令、日志、录屏或截图。等待下载、校验、依赖安装、版本与架构读回。详情页应显示已安装版本及“打开”“卸载”。切回同一终端执行 `vendor27_check installed before`。
2. 点击商店“打开”，待真实应用窗口稳定后执行 `vendor27_check first installed`。记录窗口属于许可提示、登录页还是其他明确页面。不得代替用户确认第三方协议、扫描二维码、发送消息或加入会议。用应用正常退出命令，若关闭仅隐藏到托盘则从托盘退出。确认后执行 `vendor27_check closed first`。
3. 再从商店点击“打开”，稳定后执行 `vendor27_check reopened closed`。再次正常退出并执行 `vendor27_check exited reopened`。任何强制终止均不得记作正常退出。
4. 在商店详情点击“卸载”，按系统提示授权，等候应用恢复为可安装状态。执行 `vendor27_check removed exited`，然后执行 `dpkg --audit` 核对无残留未配置包。保留各步 JSON、经脱敏的原生操作截图和应用实际状态说明。脚本要求商店新增成功事务、真实 dpkg 状态和 .desktop 归属吻合，仅统计受测应用的可见窗口，不收集标题或窗口内容。关闭虚拟机前将已核准的测试证据转存到验收目录。

如需补验 GIO 桌面入口和 QQ 渲染进程隔离，另用干净快照重复第 1 步，再执行下列命令。它只替代第 2–3 步的应用启动检查，不能证明用户点击过商店“打开”。窗口只隐藏或无法正常退出时，记录失败并按图形流程复核。

```bash
python3 -IB launch_vm.py --app "$app" --allow-disposable-launch \
    --previous "$evidence/installed.json" > "$evidence/exited.json"
# 通过商店卸载并等待读回，然后执行
vendor27_check removed exited
```

独立使用测试夹具确认网络中断、授权过期、空间不足、架构错误和内容变化均不会导致未校验的软件被安装。恢复网络、释放临时空间或取得已审核版本后重试。对无法继续的协议页只记录到达该页的证据。账户、通讯、会议和实体硬件需单独授权验收。

## Windows 兼容层的独立证据

[Wine 测试工作流](https://github.com/bzm2008/ming-os/actions/runs/52122518116)使用 Debian 13 的 Wine 10.0、4 GiB 隔离容器、无网卡和普通测试用户。由本目录的 C 与 WiX 源文件生成 x64 便携 EXE 和 MSI。分别核对同一文件身份、独立前缀、启动入口、真实可见窗口、正常关闭、重开和卸载，读回保留的测试资料。此次便携程序首开与重开分别为 3218 和 296 毫秒，MSI 安装后分别为 292 和 296 毫秒。该数据限于这次测试，不代表第三方 Windows 软件兼容性、图形授权、驱动或反作弊能力。

## 正式候选的 WorkBuddy 商店验收

仅在 `codex/ming-os-27-release` 的隔离工作流 `ming-27-release-vendor-session.yml` 中运行。提交前核对 `tools/vm27/vendor-release-candidate` 绑定的镜像任务、源码提交、SHA256 与字节数，在 `vendor-release-checkpoint` 中显式选择 `["workbuddy"]` 或同批的其他已审核品牌。每项使用独立的 4 GiB、48 GiB 空白系统盘和一次性本地拥有者。不要在宿主或真实用户桌面运行探针。

- WorkBuddy 需要镜像内实际的厂商提供器放行 5.11.8 指定摘要。官网占位记录、名称或其他版本都不能授权。商店真实搜索“腾讯 AI 办公助手”，再核对中文卡片、详情绑定的厂商包、安装确认框与独立 Polkit 质询。微信、QQ 和腾讯会议分别搜索“微信”“腾讯聊天”“腾讯会议”。
- 仅在首次商店授权下载期间放行两个固定 TLS 主机 `www.workbuddy.cn` 和 `download.codebuddy.cn`，分别获取腾讯版本元数据和固定 DEB。没有通用出网、代理监听或第三方后备。需要额外联网的依赖方案会拒绝，缓存内的签名源依赖仅在无需联网、不触发升级且明细明确时允许。应用启动前撤销下载通道并核对无载波。
- 两次启动均点击已安装商店的“打开”，记录包拥有的稳定窗口并只发送窗口管理器关闭请求。9 秒时记录余留进程，有进程则继续到 20 秒。若窗口仍可见则停止。每次观察结束后让客户机正常关机，第二次和第三次开机均没有网卡。第三次开机确认未自动启动后才从商店重新授权卸载，核对用户记录、系统事务、桌面入口、软件包和 dpkg 审核。绝不强制结束应用进程。
- `window_lifecycle_passed` 表示下载、安装、开窗、关窗、冷启重开和卸载链路。若后台驻留或未能核实渲染进程的 NoNewPrivs 与 Seccomp，报告会保留实际证据，标记 `window-cycle-only` 并使严格验收失败。核对 `windows`、`launch_samples`、`reopen`、`remove` 和 `network_counts`。任何结果都不代表已验证另一个版本升级、账号登录、许可接受、在线 AI 或全部沙盒边界。
