# 26.4.5 Preview 旧桌面兼容试验

这个目录只用于 GitHub Actions 的一次性虚拟机。没有发行包、升级通道、签名步骤、设备端安装入口或对外 NTP 请求。它独立于 26.4.5 → 27 的系统升级演练。

## 可以复现的旧行为

基线为 `e6c822a4c3d22cc04e50b9d8caba402d70862846`。本地从仓库根目录运行以下命令，仅执行源码和假环境测试。浅克隆缺少该对象时会跳过 3 项历史测试。

```sh
python3 -B -m unittest discover -s tools/beta27/legacy-controls -v
```

- `modules/01_base.sh` 的 `deploy_time_sync` 在 NetworkManager 上线时调用 `sync`。网络就绪后无条件请求 `set-ntp true`，再重启服务。45 秒未获确认仍返回成功。旧设置页随后重读状态，退出码为零不能证明已校准。构建采用 minbase、无推荐依赖，启用服务的失败被忽略。是否实际缺包取决于旧镜像读数。
- `assets/ming-taskbar.py` 的快捷菜单请求 `--page sound`。旧 `ming-settings.py` 的 `PAGE_ALIASES` 缺少这个别名，初次打开时回到首页，已有窗口会提示页面不可用。显示页有分辨率、方向和界面缩放。两个设置入口均未调用现有的 `DeviceController.set_volume` 和 `set_brightness`。
- 假后端模拟第一次写入音量成功后解除静音失败，旧控制器会继续换后端写默认输出。亮度模拟采用 `intel_backlight,backlight,11,73%,15`，旧解析器期望最后一列为百分比，因而拒绝将 11/15 视为 70% 的可达舍入值。这些是特定输入下的复现，尚未确定用户设备的具体输出、背光驱动或权限。

若继续做音量和亮度兼容试验，先补旧页面路由和两个异步控件。可以复用 `desktop/shell/ming_shell/levels27.py` 的目标设备确认、单次写入和实际值读回。需单独适配 GTK4 页面、旧输出记忆和 X11 软件调暗。内屏亮度与外接显示器分别验证，保留软件调暗的恢复入口。当前试验不会修改这些页面或设备。没有在物理扬声器、内屏、外接屏上验收。

## CI 边界与判定

沿用 `.github/workflows/ming-27-old-clock.yml` 的依赖和旧版签名核验。先由 CI 在临时目录准备 Debian trixie 官方仓库的 amd64 校时服务依赖。APT 校验仓库签名和包摘要，文件不进入上传产物。runner 只使用旧版 ISO，不需要 27 镜像。

```sh
bash tools/beta27/legacy-controls/prepare-provider "$RUNNER_TEMP/legacy-provider"
sudo env CI=true GITHUB_ACTIONS=true LIBGUESTFS_BACKEND=direct /usr/bin/python3 -B \
  tools/beta27/legacy-controls/rehearse.py "$LEGACY_ISO" \
  "$RUNNER_TEMP/legacy-controls" "$RUNNER_TEMP/legacy-provider"
```

1. 使用 `vm27.legacy.old_install` 确认固定 ISO 摘要、UEFI 安装及首次冷启动，正常关机。新建 qcow2 子层，复核 A 槽、版本、构建提交及旧程序摘要。仅在该子层写入试验。QEMU 无网卡，虚拟机内只允许回环和测试 dummy 接口，时间源限定为本机的 192.0.2.123。
2. 先观察旧助手和原 dispatcher 在无应答情况下的行为。缺服务时须复现重试失败；已有服务时验证手动关闭后旧事件会重新开启它。适配器保留旧 `status --json` 和 `sync` 接口，复用 27 的时钟实现和事件服务。只有测试驱动模拟用户明确选择时才能补缺失依赖或切换自动校时。依赖不兼容时让 dpkg 拒绝安装，禁止强制覆盖。
3. 手动模式下联网和重试不得启用 NTP。主动打开自动校时后，断网事件应在 5 秒内返回。恢复虚拟网络后，必须收到本地请求、有 systemd 同步确认、时区不变，且在 60 秒内将模拟的 90 秒偏差缩小到 2 秒内。
4. 关机后读取 `probe.json`，重新选择只读基盘，对比整个基盘 SHA-256 与旧程序摘要，确认试验文件不存在并记录 `rollback.json`。临时磁盘随 CI 工作目录销毁。未再次启动撤销后的基盘。`legacy-source-check.json` 仅记录已安装旧桌面代码的静态检查。

该试验覆盖旧系统服务和设置页助手协议，不覆盖 GTK 界面点击、Polkit 授权交互、实际公网时间服务器可达性或宿主时钟。
