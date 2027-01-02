# 窗口拖动和输入切换专项

集成人在 `codex/ming-os-27-0-1` 上新增或更改 `tools/qa/inputs2701/request`（例如单行 `01`）触发 `ming-2701-inputs.yml`。触发内容不作为可执行参数。只发布本次记录 `ming-2701-inputs`，不走 ISO、签名、安装或 OTA 流程。

Debian 13 容器从签名软件源安装依赖。运行期使用普通测试用户、只读源码、私有临时 HOME、断网容器、独立 D-Bus 和 Xvfb。没有宿主显示、输入设备、真实登录资料或外部账户。Meson 构建当前 ming-wm 并运行 WM 套件，随后执行原有 X11 焦点和合成器回归及铭言设置测试。

## 判读

检查 `fresh.json`、`upgraded.json`、`restart.json` 的 `passed` 和 `stage`，结合 `commit.txt`、`versions.txt`。每种场景重新启动窗口管理器和 Fcitx，最后一种复用升级场景的配置目录。失败可查未完成阶段；无报告时先查构建和原有回归日志。

- 传统标题栏使用未声明自绘的合成 X11 客户端，由真实 WM 创建外框。XTEST 模拟左键拖动，要求实际桌面坐标变化正确，松手后不粘连。Alt+F10 最大化后点按不还原，拖动才还原。Alt+F7 键盘移动中销毁客户端，之后须仍可编辑。
- 自绘标题栏由 GTK 3 HeaderBar 创建。检查只发客户端消息不能触发移动，实际按住主键拖动可移动及从最大化恢复。工具包自定可拖拽区域，WM 不抢文本框等普通控件。窗口侧按 [EWMH 交互移动和缩放](https://specifications.freedesktop.org/wm/latest/ar01s04.html) 的指针请求与取消流程处理，不允许仅凭外部消息开启全局键盘抓取。
- 注册 Fcitx 的主切换键，让左右 Shift 单独松开时生效，保留 Ctrl+空格。上游 [Fcitx 按键处理](https://github.com/fcitx/fcitx5/blob/5.1.12/src/lib/fcitx/instance.cpp) 在释放修饰键时检查是否为单键。普通旧模板备份为 `config.ming2701-shift.bak`，自定义内容和已有备份保持不动。测试既检查引擎状态，又检查 GTK 拼音实际提交、Shift+字母、Shift+方向选取、Qt 6 输入框、Tab 和反向 Tab。
- Qt 6 只建普通输入和掩码输入控件，输入内容为合成样本，不导出字段内容。不能据此判定安装器流程或系统权限已经通过。XTEST 无法验证 Dell 的物理按键、触控板驱动、手势、固件或热插拔。实机及已安装系统要单独记录。
