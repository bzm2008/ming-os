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

## 临时 Ming OS 虚拟机

用同一虚拟机测试用户在已安装的 X11 桌面上操作。保留安装和卸载的真实授权界面证据。应用界面若涉及二维码、设备信息或账号，先脱敏。进入此目录后按顺序记录结果，每步检查退出码并保留独立文件。

```sh
app=qq
python3 -IB check_session.py --app "$app" --stage before > before.json
# 现在通过真实 Ming Store 选取厂商官方来源，确认安装，完成系统授权并等待读回。
python3 -IB check_session.py --app "$app" --stage installed --previous before.json > installed.json
python3 -IB launch_vm.py --app "$app" --allow-disposable-launch --previous installed.json > exited.json
# 现在通过真实 Ming Store 卸载并等待读回。
python3 -IB check_session.py --app "$app" --stage removed --previous exited.json > removed.json
```

也可以用商店的“打开”和厂商应用的“退出”逐步操作，在 installed 与 removed 之间使用 `check_session.py` 依次采集 first、closed、reopened、exited。每次 `--previous` 都指向上一步成功结果。通过托盘退出时需要记录实际操作。只关闭窗口且程序仍在后台不算退出。虚拟机驱动不会强制杀进程。

独立记录安装取消、无网络、授权过期、存储不足、错架构及包内容变化。确认不会启动下载以外的程序或安装未通过校验的软件。恢复网络、释放临时空间或取得已审核版本后重试。另行核对普通设备上的 DPI、音视频、厂商许可及真实账户业务。没有合法账户或设备授权时保留未测状态。
