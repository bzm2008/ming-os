# Ming OS 27 LightDM 登录界面

本目录独立于 greetd 和现有 Meson 目标。运行时使用 Debian 13 的 lightdm、gir1.2-lightdm-1、python3-gi、gir1.2-gtk-4.0、librsvg2-common、fonts-noto-cjk 及系统 X11。使用现有的 LightDM PAM 配置。

| 文件 | 镜像内路径 | 权限 |
|---|---|---|
| ming-lightdm-greeter | /usr/libexec/ming-lightdm-greeter | 0755 |
| ming-lightdm-greeter.desktop | /usr/share/xgreeters/ming-lightdm-greeter.desktop | 0644 |
| login27.py、conversation.py | /usr/lib/ming-os/lightdm27/ | 0644 |
| art/ | /usr/lib/ming-os/lightdm27/art/ | 目录 0755，文件 0644 |

镜像内文件由 root 持有。测试目录不安装。背景图复用 /usr/share/backgrounds/ming/terrace.png。LightDM 的 greeter-session 对应 ming-lightdm-greeter，user-session 对应 ming-session。仅在 LightDM 确认认证通过且用户身份一致后调用 start_session_sync("ming-session")。没有登录服务时入口报告失败，不进入桌面。

键盘操作使用回车提交当前提示。F2 选择用户，允许手工登录或隐藏用户时可以输入用户名。F3 选择会话语言，F4 打开电源菜单，F6 放大显示。Tab 和 Shift+Tab 移动焦点，Esc 清空输入并返回。电源操作需二次确认，默认焦点在取消按钮。

## 隔离测试

从仓库根目录执行。仅在临时 Xvfb 显示器运行，截图依赖 ImageMagick。测试不连接 LightDM、PAM 或真实用户会话。

```sh
python3 -B -m unittest discover -s desktop/greeter/lightdm27/tests
MING_UI_EVIDENCE_DIR=/tmp/ming-login-evidence GDK_BACKEND=x11 GSK_RENDERER=cairo \
  xvfb-run -a -s '-screen 0 1024x768x24' dbus-run-session -- \
  python3 desktop/greeter/lightdm27/tests/native27.py
```
