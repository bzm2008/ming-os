# 铭录工作台
Ming OS（Debian 13）的原生 GTK4 截图、录屏和轻剪辑应用。默认不录音；只有你点击截屏或录制，才会请求采集。录制、截图和项目均保存在本地，不要求 Scallion 登录。

## 快速开始
- **录屏**：选无声、系统声音或麦克风，再点「开始录屏」。系统支持时可从门户选择屏幕或窗口。暂停和继续不会把暂停时间计入有效录制时长。停止后保存 H.264 MP4，自动加入本地时间线。若已明确选择声音但音源不可用，应用提示并停止，而不悄悄改录静音。标准画质最高 1080p / 30 帧；「省资源」最高 720p / 15 帧，预览降至 320×180 / 3 帧。两种画质均保留可变帧率，不补重复帧，实际分辨率和帧率受采集源与设备性能影响。
- **截图**：选择全屏或选区，确认后保存 PNG，显示结果后可打开。关闭或取消不留下未完成的新截图。
- **时间线**：导入片段，调整入点、出点，拆分、排序或删除；支持撤销和恢复。项目另存为 `.mingrec`，记录对本地原视频的引用，不复制或改动源文件。移动素材后要先恢复其原始路径；保存与导出不会覆盖同名文件。
- **导出**：MP4（H.264 + AAC）和 WebM（VP9 + Opus）使用 720p/30 fps；无声片段可与带声片段拼接。MLT 继续用于辨识素材和时间线帧数，FFmpeg 一次处理一个片段，避免 Debian MLT 7.30 直接输出 AAC 时出现的音频错误及丢失视频。临时处理使用输出目录所在磁盘，需要可用空间。

默认遵从桌面权限窗口。仅在确认是 **X11** 且用户对本次操作主动将「X11 备用截取」切为「本次已允许」时，门户不可用才使用 X11 采集（录屏为整桌面；截图可用 scrot 选区）。拒绝或取消后不静默再采集，Wayland 不绕过门户。Wayland 门户能选择哪些区域由当前桌面实现决定。物理麦克风、真实系统声和全部 Wayland 场景仍要在目标系统验收。

## 设计
Ming OS 27 的原生 GTK4 界面以左侧导航切换屏幕录制、截图和视频剪辑。取景区的初始插画由 Cairo 绘制，只有开始截取后才显示实际画面。[OpenDesign 旧版设计稿](design/README.md) 留作历史参考。

## 安装与复测
Ming OS 镜像已包含应用集成。Debian 13 开发机可从官方源安装：
```sh
sudo apt install ffmpeg python3-mlt libmlt-data python3-gi python3-gi-cairo gir1.2-gtk-4.0 \
  gir1.2-gstreamer-1.0 gstreamer1.0-pipewire gstreamer1.0-plugins-base \
  gstreamer1.0-plugins-good pipewire pipewire-pulse pulseaudio-utils \
  xdg-desktop-portal xdg-desktop-portal-gtk scrot
/usr/bin/python3 apps/ming-recorder/main.py
```
Wayland 需要与目标桌面匹配且提供 ScreenCast 的门户后端；GTK 门户包不是通用的 Wayland ScreenCast 替代品。源码运行时不需要 root。验证覆盖：X11 隔离桌面全屏/选区截图、录制暂停恢复、输出探测、项目重开、MP4/WebM、合成音轨。另在真机核对门户、麦克风与系统声、长录制、显示缩放和多显示器。4 GiB 整机指标按 [整机验收清单](../../docs/ming-desktop-4gb-acceptance.md) 记录，不以更大内存宿主机的单应用采样代替。

### 4 GiB 画质对照

在同一台实装或限制为 4096 MiB 的测试机上，用同一分辨率、同一个浏览器与办公负载、同一授权来源和同一声音选择，分别录制标准与省资源模式。每轮使用同一个带可见变化的本地画面，至少 5 分钟，并在相同时间暂停、恢复、停止；交换顺序再测，避免把首次启动或缓存的差异算进画质。若是 X11 备用方式，两轮都要分别明确允许，且不能与 Wayland 结果混为一组。

对两段 MP4 运行 `ffprobe -v error -count_frames -show_entries stream=codec_type,width,height,nb_read_frames,duration,avg_frame_rate -of json 文件.mp4`，按实际解码帧数除以视频时长比较平均帧率，不以封装声明的帧率代替实测。并记下保存后的可用内存低点、OOM、界面响应和预览状态；帧率上限不是达到目标帧率的承诺。QEMU 软件模拟结果单独标记，不能代替真机、物理麦克风或 Wayland 门户实测。


### 采集帧率和时长说明

录制端只把实际采集到、且不超过所选上限的帧送入尺寸转换和编码。标准画质不再补帧凑满 30 帧；低速来源会生成可变帧率 MP4，帧间隔保留录制画面的真实节奏。预览单独降频，不限制录像主路；录像队列仍有界，设备跟不上的时候仍可能少帧。编码器、声音选项、门户授权和 X11 备用许可未改。时间线导出仍按它自己的 720p / 30 帧设置。完整静止或中断期间没有帧时，文件的末尾以最后可编码画面为准，不承诺额外生成帧来补齐计时。

针对标准档的改动，建议在同一 4 GiB 工作负载下分别采集修改前后录像，通过源帧数、补帧数、队列输入／输出、视频时长与实际解码帧率排查瓶颈；用带动作的低帧率样本检查前后画面变动，并比较暂停排除后的有效录制时长。软件模拟中的改善不能推断到真机帧率。

### Ming OS 27 工作流回归

在 Debian 13 上安装上述依赖与 `xvfb xauth dbus-x11 python3-pytest fonts-noto-cjk`，从仓库根目录运行：

```sh
MING_RECORDER_TEST_GTK=1 MING_RECORDER_SHOTS="$PWD/recorder-shots" \
  GTK_A11Y=none GSK_RENDERER=cairo XDG_SESSION_TYPE=x11 \
  dbus-run-session -- xvfb-run -a -s '-screen 0 1024x768x24' \
  /usr/bin/python3 -m pytest -q tests/test_ming_recorder_ui.py
```

录制源为 GStreamer 测试视频，截图输入为合成 PNG。程序会在隔离的 Xvfb 中验证录制、暂停、继续、停止、按帧拆分、撤销、重做、裁剪、导出与截图。设置 `MING_RECORDER_SHOTS` 后，只有识别出 Xvfb 进程才会保存测试界面图。另可用 `1280x800x24` 复测。

### 长录像与声音中断

点击录制后才检查所选音源。系统声音使用默认播放设备的监听通道，麦克风使用默认输入设备。若对应输入缺失或声音服务不可用，按提示检查设备后重新开始。录制期间约每秒检查一次可用空间和音频输入。检测到声音服务改派设备、连续约 8 秒没有音频数据包，或保存位置剩余空间不足 64 MiB 时，提前结束录制并尝试保留可播放的片段。暂停不计入音频超时。正常的静音数据包也算有效输入，此检查不能判断麦克风是否静音。

实时 MP4 将索引留在文件末尾，避免停止录制时在慢盘上重写整个文件。仍需正常停止，断电或磁盘突然写满可能使文件无法播放。

在已安装上文依赖的 Debian 13 上，用独立 Xvfb 运行 5 分钟的省资源模式回归：

```sh
MING_RECORDER_TEST_SUSTAINED=1 MING_RECORDER_SECONDS=300 \
  xvfb-run -a -s '-screen 0 1024x768x24' \
  /usr/bin/python3 -m pytest -q -s tests/test_ming_recorder_sustained.py
```

测试只使用合成移动图案和 44.1 kHz 单声道测试音。它会暂停并继续两次，解码检查视频帧率、时长、音视频时长差和三处音频采样。未设置时长时测试 60 秒，可设 10 到 3600 秒。实际音源仍需在已授权的目标机上分别验证默认麦克风、系统播放、拔插设备和暂停期间停止录制。
