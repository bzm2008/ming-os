# 桌面 Dock 栏视觉重构任务

## 背景

Ming OS 桌面（desktop/shell/）已完成功能开发，但 Dock 栏视觉效果不理想：

**当前问题**（见截图 `docs/handoff/screenshots/05-desktop-dock.jpg`）：
1. **四周有黑边** — 看起来像窗口边框没去掉
2. **样式简陋** — 纯白背景、缺少层次感
3. **圆角不精致** — 边缘处理粗糙

**用户要求**：重构桌面 UI，让 Dock 栏更现代、精致。

## 技术背景

- **代码规模**：desktop/shell/ 有 59 个 Python 文件，约 28,652 行
- **技术栈**：Python + GTK4
- **已实现功能**：
  - Dock 可见性控制（`SetDockVisible`）
  - 全屏自动隐藏（intellihide）
  - 状态区（离线/音量/电源/时钟）

## 你的任务

**重构 Dock 栏视觉效果，参考现代桌面设计（macOS / Windows 11 / GNOME 40+）**

### 1. 消除黑边（最优先）

- 检查 GTK4 窗口属性，去掉默认边框
- 确保 Dock 窗口是无装饰窗口（`decorated=False`）
- 检查 CSS 是否有错误的 border 样式

### 2. 现代化样式

**背景效果**：
- 毛玻璃/模糊背景（如果 GTK4 支持）
- 或半透明白色（alpha 0.85-0.95）+ 轻微阴影
- 参考 macOS Dock 的效果

**圆角处理**：
- 统一的圆角半径（建议 12-16px）
- 平滑的边缘过渡

**图标布局**：
- 图标间距统一（建议 8-12px）
- 图标大小一致（建议 32-48px）
- 鼠标悬停时有放大效果（可选）

**色彩系统**：
- 遵循 Ming OS 产品原则中的"大字大图标高对比"
- 但 Dock 栏本身可以更精致（不是给老年人直接操作的）

### 3. 状态区优化

- 图标清晰、对齐
- 时钟字体易读
- 电源/音量指示明确

## 交付标准

1. **代码改动**：
   - 修改 `desktop/shell/ming_shell/` 中的相关文件
   - 可能涉及：窗口初始化、CSS 样式、布局代码

2. **测试**：
   - 本地无法运行完整桌面（macOS 环境）
   - 但要确保代码语法正确
   - 不要破坏现有的 990 个测试

3. **文档**：
   - 在 `desktop/shell/CHANGELOG.md` 中记录改动
   - 说明哪些文件被修改、为什么

## 禁止事项

- ❌ 不要改变 Dock 的功能逻辑（全屏隐藏、可见性控制等）
- ❌ 不要破坏现有的 D-Bus 接口
- ❌ 不要引入新的依赖（只用 GTK4 + Python 标准库）
- ❌ 不要改 desktop/ 之外的文件

## 参考资料

- 当前截图：`docs/handoff/screenshots/05-desktop-dock.jpg`
- GTK4 文档：https://docs.gtk.org/gtk4/
- GTK4 CSS：https://docs.gtk.org/gtk4/css-overview.html
- 现有代码：`desktop/shell/ming_shell/shell_service.py`（dock 控制逻辑）

## 验收

完成后：
1. 说明你改了哪些文件
2. 解释黑边的根因和解决方案
3. 描述新的视觉效果（如果能生成 mockup 图更好）

**时间目标：2-3 小时完成**
