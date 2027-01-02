# 青岚流光窗口和指针验收

## 实现边界

- 自研 ming-wm 负责系统标题栏，位置保持右侧从左到右为最小化、最大化或恢复、关闭。默认青玉底衬，`MING_WM_BUTTONS=quiet` 可在下次启动对照无底衬版本。高对比模式盖过两个配色方案。两套都在失焦时降低色彩强度，并始终绘制符号。
- 鼠标左键按下只进入按压态，松开时仍指向同一按钮才执行。Alt+F4、Super+逗号、Alt+F10、Super+方向键、Alt+F7/F8 保持原有操作。支持 WM_DELETE_WINDOW 的应用自行决定如何处理未保存文档。旧式应用不声明该协议时仍有原有断开 X 连接的兜底行为，不能保证弹出保存提示。
- GTK、Qt、Electron 是否自绘由窗口属性决定。WM 不给自绘窗口再加外框，不替换第三方控件。设置中心可按需加载 `assets/ming-cursors27/window-controls.css`，高对比时让原生主题接管。配色与文字缩放在 WM 启动时读取。默认标题高 28 像素、字号 13，设置 200% 后高 54 像素、字号 26。切换时应注销并重新登录再验收，不强行重启正在工作的窗口管理器。
- 三键使用共用的按需光栅缓存，四种符号分别有聚焦和非聚焦的三种交互状态，像素上限约 150 KiB。没有持续刷新的动画，也不调用模糊滤镜。使用 24 位 X11 回环会话验收，其他色深保留独立的黑白绘制回退，需分开验证。

## 光标接入

在 Debian 镜像暂存区运行以下命令，参数指向已有图标主题所在的目录。依赖 python3-pil，生成约 5.3 MiB 的 Xcursor 主题。保留 adwaita-icon-theme，未覆盖的状态继承 Adwaita。

```sh
python3 -B assets/ming-cursors27/build.py "$DESTDIR/usr/share/icons"
install -Dm755 assets/ming-cursors27/apply-session "$DESTDIR/usr/local/lib/ming-os/ming-cursors27/apply-session"
install -Dm644 assets/ming-cursors27/window-controls.css "$DESTDIR/usr/local/lib/ming-os/ming-cursors27/window-controls.css"
```

会话助手只接受 `MingJade`、`Adwaita` 和 8 至 256 的整数大小。使用用户选择的逻辑大小，尊重已有的大光标偏好。以普通用户、已连接的 X11 会话执行，依赖 x11-xserver-utils 中的 xsetroot、xrdb。只刷新根窗口箭头和当前会话 Xcursor.theme、Xcursor.size。设置中心负责持久化选择并同步 GTK。不要为切换指针修改鼠标加速、速度或人为锁定全局环境变量。已缓存旧指针的第三方应用可能要重启才能更换。

## 可复现测试

1. 离线运行 `python3 -B tools/qa/windows27/sprites.py "$evidence"`。C11 编译器和 Pillow 直接调用产品代码，产出 `jade-compare.png`、`cursor-compare.png`、`sprites.json`。按钮对照图把三种按钮的状态并排表示，实际光标每次只悬停一处。对比度测量针对符号实心笔画与局部底色，不代表原生应用整窗可访问性。
2. Debian 13 使用 `.github/workflows/ming-27-window.yml` 的依赖，包含 GTK3、GTK4、PyQt6、XTEST、XFixes、libXcursor、Pillow、xrandr 和 Xvfb。运行 Meson 的 wm 套件后，以测试普通用户运行 `bash tools/qa/windows27/run.sh /tmp/wm-trial/wm/ming-wm "$evidence"`。脚本丢弃继承的显示会话，建立临时 HOME、D-Bus 和独立 Xvfb，禁止附加到日常桌面。
3. 分别查看 jade、quiet、dark-large、contrast、dual 的 result.json、窗口截图及 WM 日志。测试从真实指针事件、窗口属性、几何位置和屏幕像素读回结果。覆盖长中文标题、取消关闭、最小化后激活、键盘缩放、拖动、左右平铺、菜单不打断平铺、GTK3 未保存提示取消、GTK4 自绘、Qt6 系统标题栏、两块逻辑屏幕跨屏拖动与最大化、光标热点和切回 Adwaita。缺少两个有效 RandR 监视器时 dual 写入 accepted=null，不能按通过计。
4. 在已安装候选的隔离测试系统内，若存在 Ming Tea 的 Electron 运行时，额外检测系统框与自绘框。脚本不下载运行时，不关闭安全隔离。其余环境的 electron 字段明确标出未验证。Xvfb 的两个逻辑屏幕不能代替多块物理显示器。

光标检查在 X11 上加载 24、48 和 96 三种尺寸。Xvfb 可能只返回 1×1 的动画包装层。watch 和 progress 通过 libXcursor 逐一载入各 12 帧，由独立 XCB 连接读回每帧几何、热点和像素摘要。每种图形的 12 帧必须互异。检查 `animation-frames.json` 分辨包装层与真实单帧，此用例无法证明显卡上的动画播放时序。

## 候选机另验

在可丢弃的 2 GiB 和 4 GiB 虚拟机分别登录，检查默认外观、原光标切换、重登保留、放大光标、浅深壁纸和真实应用菜单。对照设置前后鼠标速度与加速保持原值。在可授权的双屏环境另测上下排列、拔除副屏后恢复、HiDPI 混合缩放、睡眠后恢复。截图只使用合成测试文档，保留每次实际运行的 commit、ISO 摘要、设置和失败日志。
