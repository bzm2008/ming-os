# Ming 常用工具

六个桌面入口共用一个 GTK 4 窗口，按需加载页面。切换页面会先保存当前便签。安装时把应用代码、CSS 和 SVG 放在 `/usr/local/lib/ming-os/ming-tools/`，将可执行的 `main.py` 链接到 `/usr/local/bin/ming-tools`，将六个 `.desktop` 文件放入应用目录。

| 入口 | 命令示例 | 用法 |
| --- | --- | --- |
| 便签与待办 · 铭笺 | `ming-tools --page notes` | Ctrl+N 新建，Ctrl+F 搜索，Ctrl+S 保存，Ctrl+Z 撤销当前编辑。勾选待办后可以标记完成，回收站中可恢复原文。 |
| 日历提醒 · 铭记 | `ming-tools --page calendar` | 选择日期和本地时间，填写内容后添加。提醒同时是一条待办。点击提醒标题可在便签中改内容、更改时间或取消提醒。 |
| 照片 · 铭览 | `ming-tools --page photos -- "山谷 01.jpg" 山谷.png` | Ctrl+O 选择多张图片，也可以打开一个文件夹。左右方向键翻页。向右旋转和居中裁剪只影响预览，另存为 PNG 时保留原图。 |
| 视频 · 铭影 | `ming-tools --page video -- 旅行.mp4 字幕.srt` | 选择本机视频和可选字幕，点击播放。可按需把视频路径交给媒体助手。 |
| 压缩解压 · 铭解 | `ming-tools --page archive -- 资料.zip` | 在归档管理器中检查内容并选择解压位置，也可选文件或文件夹创建新压缩包。 |
| 打印扫描 · 铭印 | `ming-tools --page print` | 打开打印机配置、扫描仪或铭阅。打印和扫描由对应应用完成。 |

## 数据和提醒

- 便签、回收站和提醒保存在 `$XDG_DATA_HOME/ming-tools/journal.sqlite3`，默认位于 `~/.local/share/ming-tools`。目录权限为 0700，数据文件为 0600。内容没有额外加密，不随 Ming 账户同步。恢复和标记完成后可继续编辑。切换便签会重置文字撤销历史。
- 应用运行时每 15 秒检查一次到期事项。应用关闭期间不常驻、不新建计时任务，下次启动时补发错过的提醒。桌面通知仅显示条数。点击日历中的「已到期」定位最早一条未完成提醒。时间按创建时的本地时区换算为绝对时间。
- 「AI 整理」仅处理选中并确认的 1 至 6000 个字符。先展示完整请求，点击确认后才交给系统 Scallion 服务。系统可能按账户选择模型和计费。账户变更会阻止发送或丢弃过期回答。取消等待会断开本机连接，已发送的请求无法撤回。可对照原文后另存成新便签，删除副本不影响原文。
- 照片只读取所选普通文件或所选文件夹的当前层，跳过文件符号链接，最多 500 张、每张最多 2500 万像素。预览不写入缩略图缓存。动画和多页图限首帧预览。导出会按相机方向校正并移除元信息，遇到重名时请换一个文件名。预览后原图发生改变时需重新预览。

## 依赖和检验

Debian 13 需要 `python3`、`python3-gi`、`gir1.2-gtk-4.0`、`gir1.2-adw-1`、`librsvg2-common`、`python3-pil` 和中文字体。通知使用 `libnotify-bin`。视频、归档和设备页面分别调用 `mpv`、`file-roller`、`system-config-printer`、`simple-scan`，可选 `ming-media-assist`、`ming-reader`。AI 依赖系统的 `ming_sca_settings.py` 和账户服务。

从仓库根目录运行以下离线测试。GTK 测试另需 Xvfb、xauth、dbus-run-session 和 ImageMagick。

```sh
python3 -B -m pytest -q -p no:cacheprovider tests/test_ming_tools.py
evidence=$(mktemp -d)
bash apps/ming-tools/smoke.sh "$evidence"
```

脚本在临时个人目录和隔离会话中使用合成样本，分别运行 1024 × 768 与 1280 × 800。AI 和媒体命令使用替身。截图不能验证真实账户、视频解码、打印机或扫描仪。
