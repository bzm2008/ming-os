# 27.0.2 有线网络隔离验收

此任务由主线程审查后执行。只在 `codex/ming-os-27-0-2` 修改 `tools/qa/ethernet2702/request`，内容为单行 `ethernet-real-NN`（两位编号），才触发受限工作流。仅提交测试代码不会触发。

使用与 ISO 工具相同的固定 Debian 13 基础镜像，正常构建阶段获取签名 APT 包；运行阶段独占 Docker network namespace、初始只有 loopback、无网络、无宿主挂载。去除全部 capabilities 后仅增加 `NET_ADMIN`，禁止新增权限，不允许特权容器或扩容权限，不对外监听。`/sys` 必须是只读。使用两个无外界连接的 veth，管理一侧并由独立真实 NetworkManager、独立 system D-Bus 和 Xvfb 运行真实设置窗口。服务不使用宿主 `/run`、不激活其他系统服务、禁连互联网探测及 resolver 修改；输出仅包含合成的 RFC 文档地址（192.0.2.0、198.51.100.0、203.0.113.0、2001:db8::）、测试结果和截图，不导出 daemon 原始日志。运行过程不使用任何真实设备或账户，不调用虚构 D-Bus 服务或伪造 NM 数据。

核心通过条件：

- 真实 `ming-device-control ethernet-status --json --no-internet-probe` 读取合成端口 IPv4 与 DNS，内核 `ip -j address` 读回地址，GTK 实际有线页可见且一致，不显示已通互联网。DNS 仅验证 NetworkManager 已配置的地址，不测试解析功能。
- 真实 `nmcli device disconnect` 后，不手动刷新，已显示的旧 IP/DNS 被清除。
- 修改原 NM profile 的静态地址，在 GTK 点「重连此接口」，通过真实 helper 重新连接并读回新 IP/DNS。
- 切到无线标签，修改并 reapply 有线地址，再返回有线标签，读取新地址及 DNS；自动配置事件不丢失。
- 仅当该 namespace/link 支持 IPv6 时附加真实 IPv6 地址和 DNS；确切结果单列。若真实 NetworkManager 将 veth 分类为不同于 `ethernet` 的设备类型，会记录实际类型并停止；不会伪改类型来匹配现有产品。不能通过增加 capabilities、重挂 `/sys`、修改宿主网络、跳过断网边界来获得通过。

Artifact `ming2702-ethernet` 含精确提交、构建镜像 ID、`ethernet.json`（真实包版本、产品脚本摘要、阶段 IP/DNS/窗口文字及失败阶段），与阶段截图。主流程失败应保持失败，IPv6 unavailable/not_verified 单列。这里的测试验证源码组件与 NetworkManager/GTK 的真实隔离协作；不代表安装 ISO 的完整回归、物理网卡、外网连通或实机休眠唤醒。
