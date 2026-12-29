# 27 中文细笔画对照

仅在 `codex/ming-os-27-release` 推送且 `tools/qa/cjk27/request` 内容变化时执行。预设请求用于基线，产品调整后须再更新请求。产物 `ming27-cjk-<commit>` 内有两份源码 ID、文件摘要、32 个场景、逐场景 JSON、进程日志与 SHA256SUMS。

- 参照版本是 C04 源码 `840c035ac465630abb3e45ed395cd2292239c8bb`。两版共享同一临时 Debian 13 容器镜像，记录实际库版本。每个场景新建无网络、非 root、独立 HOME、D-Bus 与 Xvfb 环境，使用 zh_CN.UTF-8、96 dpi、GTK4 Cairo。1366×768 和 1920×1080 下分别写入并回读 100/125/150/200% 的 GSettings 文字比例。固定 GDK_SCALE=1，不等同于显示器分数缩放、硬件合成、安装镜像或拍屏测试。
- C04 的 `app_gtk.py` 在正常底部 Taskbar 路径下选 `menus27.StartMenu`，样式在 `art27/shell.css` 的 `.app27`。通过真实 X11 点击打开该入口，应用名单为四个不可启动的合成 .desktop，状态快照为合成数据。旧 `assets/ming-app-drawer.py` 的 GTK3 11px/500 规则不用于这条路径。设置使用原生模式首页，先留原始首页与导航截图，随后仅在进程内将四个未选中导航项替换成同一组文字，不增加样式。
- 每组 `page.png` 是屏幕原始无损截图，`text-hidden.png` 是临时把文字透明度设为 0 后的同画面。`zoom-0..3.png` 按蓝牙管理器、设置中心、软件安装、输入法顺序由前者按 GTK 位置最近邻放大 8 倍。查看 `evidence.json` 中的实际 Pango runs、字体、字重、基线、墨迹/分配矩形、逐字差分像素与逐行峰值。GTK Xft 与 fontconfig 为环境记录，以真实 run 为字体选择证据。
- 缺字、意外字族、隐藏、越界、省略、明显空白、缩放未生效和进程错误都会报错。像素阈值只能检出近乎空白的字，不等于证明每条横画都完整；需逐项对照 PNG，尤其是“蓝”“牙”末横。不同 GTK 版本、默认字体与字体包可能影响结果。未做硬件、实际安装路径和显示器验收。
- 无需图形桌面的窄测试可用 `python3 -B tests/test_cjk27.py`；差分测试依赖 Pillow。
