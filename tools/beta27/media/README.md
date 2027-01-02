# 若蘅网页播放验收

可将 MING_LIVE_CHANNEL 指定为 cctv1、cctv2、cctv5 或 cctv13，默认使用新闻频道。只在一次性 Debian 13 图形测试环境用无个人数据的普通用户运行。CI 预装下列包，留出至少 40 分钟。仓库根目录执行最后两行。运行器不会安装依赖或改系统配置。

```sh
# 测试环境准备阶段的包清单
apt-get install --no-install-recommends python3 firefox-esr firefox-esr-l10n-zh-cn ffmpeg \
  pulseaudio pulseaudio-utils dbus dbus-x11 xvfb xauth fonts-dejavu-core fonts-noto-cjk ca-certificates
# 以下命令以测试用户执行
python3 -B -m unittest discover -s tools/beta27/media
MING_DISPOSABLE_X11=1 tools/beta27/media/run > /tmp/media.json
```

运行器新建临时 HOME、Firefox 配置、Xvfb、D-Bus 会话和 PulseAudio 空输出。Firefox ESR 有前台窗口，[Marionette](https://source.firefox.dev/docs/remote/marionette/) 只通过临时配置声明的回环端口操作网页。保留 Firefox 安全、自动播放和扩展策略。不要挂载个人目录、开放自动化端口或为容器增加特权。只收集 `media.json`，即使失败也保留。正常退出会清理临时目录。

- `fixture` 用 FFmpeg 合成 12 秒 720p / 24 fps 测试图和 1 kHz 提示音，经回环页用 MSE 播放 H.264 + AAC 分片 MP4。检查播放结束、图像尺寸、首帧、进度、有效帧、虚拟输出和 Web Audio 识别的提示音。
- `cctv13` 仅打开[央视网 CCTV-13 官方直播页](https://tv.cctv.com/live/cctv13/index.shtml)，将鼠标移入播放器，识别可见的文字、图标按钮或无遮挡的视频，播放和取消静音各至多点击一次。若现有视频仍暂停且已有元数据，在无明确限制提示时最多调用一次公开的 `play()`，只保留结果类别。不读流地址、不录制、不截图，不保存请求或页面文字。页面加载限 30 秒，之后最多等 60 秒确认大尺寸可见视频的帧与时间共同推进，以及无限时长或向前移动的可寻址范围。跨框架或自绘播放器无法确认时判未通过。
- 直播开始后每约两秒采样。实时时长和扣除停滞、跳转后的有效进度均须达到 1800 秒，最多观察 1920 秒。连续停滞 30 秒、采样间隔超 10 秒、换播放器或退到后台均失败。有效帧数至少 18000，丢帧低于 10%，至少 95% 的采样需同时有播放进度、音轨、未静音和虚拟输出活动。直播输出活动是间接指标，不能确认真实扬声器听感或音画同步。

退出码 0 仅表示两个媒体检查通过。分别核对 `fixture.status` 和 `cctv13.status`。裸 Debian 只能作为 ESR 基线。若要判断若蘅环境，请在已按 `apps/ming-browser/install.sh --image` 预置产品组件的隔离环境核对 `policy_present`、`ruoheng_active` 与 `ublock_active`。后两项取自直播开始前该临时配置的扩展状态，空值表示未确认。Xvfb 验收不覆盖 ISO 启动、真实 GPU 或声卡。

## 直播启动诊断

- `site_region`、`site_rights`、`site_authorization`、`site_browser`、`site_unavailable` 表示识别到页面可见的对应提示，停止操作。未命中提示也不能排除站方限制。
- `no_media_source` 表示媒体元素为空或没有可用资源，`no_media_metadata` 表示尚无媒体元数据。两项均无法单独定位站方、网络或扩展的影响。没有主页面可见播放器时返回 `no_visible_player`。
- `awaiting_user_play` 表示有播放提示或按钮但尚未确认激活。`browser_play_denied` 表示 `play()` 被拒绝，结合 `play_result` 和 `activated` 判断。`paused_after_activation` 仅证明页面已收到用户操作后仍处于暂停状态。
- 对照 `trigger`、`clicked_play`、`source`、`ready` 和 `startup_frames`。即使 `play_result` 为 `resolved`，也须通过持续播放验收。可选的离线控件测试为 `node tools/beta27/media/test_sample.cjs`。
