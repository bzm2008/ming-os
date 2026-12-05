# 铭录工作台
Ming OS（Debian 13）的原生 GTK4 截图、录屏和轻剪辑应用。默认不录音；只有你点击截屏或录制，才会请求采集。录制、截图和项目均保存在本地，不要求 Scallion 登录。

## 快速开始
- **录屏**：选无声、系统声音或麦克风，再点「开始录制」。系统支持时可从门户选择屏幕或窗口。暂停和继续不会把暂停时间计入有效录制时长。停止后保存 H.264 MP4，自动加入本地时间线。若已明确选择声音但音源不可用，应用提示并停止，而不悄悄改录静音。当前采集最高 1080p、帧率 30 fps；实际分辨率由采集源决定。
- **截图**：选择全屏或选区，确认后保存 PNG，显示结果后可打开。关闭或取消不留下未完成的新截图。
- **时间线**：导入片段，调整入点、出点，拆分、排序或删除；支持撤销和恢复。项目另存为 `.mingrec`，记录对本地原视频的引用，不复制或改动源文件。移动素材后要先恢复其原始路径；保存与导出不会覆盖同名文件。
- **导出**：MP4（H.264 + AAC）和 WebM（VP9 + Opus）使用 720p/30 fps；无声片段可与带声片段拼接。MLT 继续用于辨识素材和时间线帧数，FFmpeg 一次处理一个片段，避免 Debian MLT 7.30 直接输出 AAC 时出现的音频错误及丢失视频。临时处理使用输出目录所在磁盘，需要可用空间。

默认遵从桌面权限窗口。仅在确认是 **X11** 且用户对本次操作主动选择兼容方式时，门户不可用才使用 X11 采集（录屏为整桌面；截图可用 Xfce Screenshooter 选区）。拒绝或取消后不静默再采集，Wayland 不绕过门户。Wayland 门户能选择哪些区域由当前桌面实现决定。物理麦克风、真实系统声和全部 Wayland 场景仍要在目标系统验收。

## 设计
使用 [OpenDesign 官方格式和导出器](design/README.md) 维护设计令牌、组件样例和单文件设计稿，运行时是原生 GTK4，不打包浏览器、OpenDesign 守护进程或 Electron。

## 安装与复测
Ming OS 镜像已包含应用集成。Debian 13 开发机可从官方源安装：
```sh
sudo apt install ffmpeg python3-mlt libmlt-data python3-gi gir1.2-gtk-4.0 \
  gir1.2-gstreamer-1.0 gstreamer1.0-pipewire gstreamer1.0-plugins-base \
  gstreamer1.0-plugins-good pipewire pipewire-pulse pulseaudio-utils \
  xdg-desktop-portal xdg-desktop-portal-gtk xfce4-screenshooter
/usr/bin/python3 apps/ming-recorder/main.py
```
Wayland 需要与目标桌面匹配且提供 ScreenCast 的门户后端；GTK 门户包不是通用的 Wayland ScreenCast 替代品。源码运行时不需要 root。验证覆盖：X11 隔离桌面全屏/选区截图、录制暂停恢复、输出探测、项目重开、MP4/WebM、合成音轨。另在真机核对门户、麦克风与系统声、长录制、显示缩放和多显示器。4 GiB 整机指标按 [整机验收清单](../../docs/ming-desktop-4gb-acceptance.md) 记录，不以更大内存宿主机的单应用采样代替。
