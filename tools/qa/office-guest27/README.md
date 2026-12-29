# 思源笔记双版本本地 DEB 隔离验收

仅在指定的 release 开发分支手动提交本目录的 request.json 触发。image 四项依次是镜像任务号、完整提交、ISO SHA256 和字节数。

```json
{"app":"siyuan","static_run":52557516413,"image":"<run> <commit40> <sha256> <bytes>","attempt":1}
```

只承认 [52557516413](https://github.com/bzm2008/ming-os/actions/runs/52557516413) 的 review (siyuan) 单项。另一个矩阵任务的失败不变。通过主线 daily27 的官方下载和静态审查模块复验两版 GitHub 发布资产与标签许可。核对原始报告摘要、桌面文件、维护脚本、主程序和沙盒辅助程序。发布资产摘要不代表独立签名或完整二进制许可审查。

运行时使用隔离网络命名空间和一台新建的 4 GiB BIOS KVM，全程无网卡。只读 ISO 只提供两个审核过的 DEB。每次操作都重新登录专用合成账户，关机后再独立读盘。

|阶段|操作及验证|
|---|---|
|old|拒绝预存同名软件、入口、别名或规则。经 Ming Store 本地 DEB 页面确认并安装 3.9.0。比对系统变化与发行包。|
|first|从实际 org.b3log.siyuan.desktop 打开，经用户进程、稳定窗口和渲染器限制核对，使用 WM 关闭。只记录首次使用界面，绝不点击协议、登录或笔记库。|
|new|用同一商店入口独立授权升级到 3.9.1。必须出现指定版本间的 dpkg upgrade，升级前后的配置样本、文件所有权和模式必须一致。|
|reopen|关机后重开新版并复查实际程序摘要、窗口、进程退出和渲染器的 NoNewPrivs 与 Seccomp。|
|remove|单独的 QA 窗口只允许固定卸载动作。模拟计划只含 siyuan，检查已装版本、别名、文件与 PKEXEC 子进程，再经系统策略独立认证。使用 apt-get remove，不进行 purge 或自动清理，不创建商店目录项或特权服务。这不计作商店卸载。|

旧规则、软件源、账户、启动项、系统权限、已有个人文件或包集出现意外变化时停止。安装程序只可在此前没有同名文件时生成自己的 /etc/apparmor.d/siyuan。仅检查磁盘规则形态和元数据，不据此推断内核已强制执行 AppArmor。对 chrome-sandbox 独立核对 root 归属、实际模式和归档哈希，同时观察普通用户创建 user namespace 的能力。若 user namespace 可用但仍观测到 setuid，则阻断后续阶段。不会更改 sysctl、目录权限或厂商参数。

## 输出边界

ming27-office-guest-siyuan 仅含 office-report.json 和 audit/report.json。isolated_cycle_verified 为隔离专项结论。始终保留 release_hold=true 和 release_approved=false。未授权联网、同步、账号、笔记编辑或对外分发。配置样本仅包括合成账户中明确筛选的配置文件，缺少样本不能认定资料保留通过。

对大文件暂存，old.guest 和 new.guest 中 chain_first_denial 为 0 表示未发现对应目录拒绝，1 到 6 分别对应 /home、HOME、.cache、ming-os、store、local-deb。chain_*_mode 为十进制 Unix mode，例如 509 表示 0775。stage_private_source_ok 与 stage_refused_changed 来自当前用户在已绑定的授权请求上只读调用原产品 private_source，不等于实际管理员安装结果。这些检查不会修改权限，也不输出真实路径、用户标识、请求令牌或密码。
