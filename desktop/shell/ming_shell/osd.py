# 职责：OSD —— 音量/亮度/输入法/工作区切换等瞬时浮层。由 Shell1.ShowOSD 触发，
#       自绘圆角半透明卡片，2 秒自动淡出；不抢焦点、不进入任务栏。
# 契约：docs/design/ming-desktop-dbus-api.md（§1 os.ming.Shell1 的 ShowOSD）
# 状态：skeleton（M3 第 5 步实现）
# 负责人：ming-shell（桌面外壳）
#
# --- M3 第 5 步的接口位置（现在留空，不建窗口）---
#
# class Osd:
#     def __init__(self, application, tokens): ...
#     def show(self, kind, value, text=""): ...
#         # kind: "volume" | "brightness" | "input-method" | "workspace"
#         # 1) 独立窗口，override-redirect（不抢焦点、不进任务栏、WM 不管）
#         # 2) 圆角半透明卡片：颜色/圆角/时长全部取自 tokens
#         #    （tokens.color("color-overlay-scrim") / get_size("radius-lg") /
#         #      get_raw("duration-slow")）
#         # 3) GLib.timeout_add(2s) 后淡出销毁
#     def hide(self): ...
#
# 触发源（M3 第 6 步接上）：Shell1.ShowOSD 方法 → 在 app_gtk.py 的
# 方法分发表里调用 self._osd.show(kind, value)

