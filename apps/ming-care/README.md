# 铭卫与铭察

Debian 13 的按需 GTK4 应用。两个入口复用一套代码，不注册定时器、登录启动项或后台服务。

## 运行与集成

`main.py` 使用系统 Python 3 隔离模式。将应用的 Python、CSS、SVG 文件放入
`/usr/local/lib/ming-os/ming-care/`，保留 `main.py` 的可执行权限。两个桌面文件放在
`/usr/share/applications/`。可将两个命令都链接到 `main.py`，也可用以下方式启动。

- `/usr/bin/python3 -I /usr/local/lib/ming-os/ming-care/main.py` 打开铭卫。可选 `--page home|cleanup|startup|devices|security|vault`。
- 同一命令加 `--monitor` 打开铭察。可选 `--page windows|processes|resources`。
- 需要 `python3-gi`、`python3-gi-cairo`、`gir1.2-gtk-4.0`、`gir1.2-adw-1` 和 `librsvg2-common`。X11 窗口管理复用 Ming Shell 的 `ming_shell.dock`，缺少外壳时仍能查看进程与资源。

## 用户操作与边界

- 快速体检读取本机网络、UDisks2 已有的 ATA SMART 状态、系统安全服务与 `dpkg --audit`。读不到的项目显示未知。网络页面只核对设备和本机路由，不探测外部地址。软件修复和驱动管理由商店、更新中心和设置接手。
- 清理只预览个人目录中限定命名规则的旧缩略图、失败预览和字体缓存。一次最多展示 500 项。默认不勾选，移入恢复区后仍占用空间。永久清空只接受已暂存的缓存。原位置出现重名文件时停止恢复，保留两份。
- 可逆的个人启动项调整仅修改当前用户已有的 XDG 桌面文件，保留其余配置。系统项、特殊格式和保护的会话组件只读。轻量模式只改变本套应用的动画及采样间隔。
- 可选 `clamav`、`clamav-freshclam` 和 `pkexec`。铭卫只在用户确认后运行固定的 FreshClam 命令，授权由系统处理。安装镜像时另行处理发行版自带的更新服务策略。扫描一次读取一个不超过 64 MiB 的非隐藏个人普通文件，以已打开的文件描述符送入引擎。仅显示所选文件的结果，不能覆盖所有归档格式或未知威胁。
- 恢复区位于 `~/.local/share/ming-care/items/`，目录权限为 0700。隔离移动要求同一文件系统，移除可执行权限，恢复后维持 0600。隔离区不能替代沙箱，也不阻止同一账户下的其他程序读取内容。
- 铭察仅在窗口映射时周期采样，默认间隔 2 秒、轻量模式 5 秒，最近 60 个样本仅留在内存。CPU 按整机总量计。进程详情不读取命令行。窗口无响应标志来自 Ming WM 的 `_MING_WM_HUNG`。只向同账户、声明 `WM_DELETE_WINDOW` 且复核身份仍一致的窗口请求正常关闭。重开仅支持已识别的系统应用，等原窗口消失后从固定桌面入口启动。没有强杀按钮。
- AI 解释先预览数字摘要，经用户确认后传给 `ming-search --query`。不附带 PID、进程名、用户名、窗口标题、文件内容或路径。网络回答仍由用户在智能搜索中发起。

## 验证

在仓库根目录运行 `python3 -B -m pytest -q tests/test_ming_care.py`。文件操作使用临时目录，扫描器与进程控制使用替身。

Debian 原生测试另需 Xvfb、xauth、dbus-run-session、ImageMagick、中文字体。运行
`MING_UI_EVIDENCE_DIR=/tmp/ming-care-evidence bash apps/ming-care/smoke.sh`。
脚本创建独立 HOME、会话总线和 1024 × 768 虚拟屏幕。若找到 ClamAV，使用临时文本匹配规则离线验证扫描和恢复。截图及 JSON 中的内存读数来自同一测试进程，不能当作独立应用的空闲资源基准。
