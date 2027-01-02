# Ming 三端前端与宠物状态体验重构计划

> **For agentic workers:** This approved plan is being executed in the current feature branch. Preserve existing untracked work and run focused tests after each client surface.

**Goal:** 统一 Ming 桌面端、手机网页和 Android 的主对话、侧栏、连接器和宠物状态体验。

**Architecture:** 保留 Pi、SCA、WebSocket、IM 和主机路由协议。桌面端、IM Hub 和 Android 分别沿用现有技术栈，通过相同的宠物状态、运行位置和连接器目录字段实现同构体验。

**Tech Stack:** Electron 原生 HTML/CSS/ES modules、Cloudflare IM Hub 原生 HTML/CSS/ES modules、Android XML/Kotlin、现有 Node 和 Gradle 测试工具链。

**Spec:** 用户批准的 2026-12-05 Ming 三端前端与宠物状态体验重构方案。

## Global Constraints

- 保留现有 Pi、SCA、WebSocket、IM 和主机路由协议。
- inspector 展开时显示完整宠物和活动记录，收起时在对话中上方显示可点击的小宠物入口。
- 云端/本地表示全局运行位置，不能伪造不可用的云端状态。
- 连接器使用官方品牌图标和本地 fallback，不依赖运行时外链图片。
- 保留现有未跟踪文件和用户改动。

## Tasks

- [x] 桌面 Electron 增加小宠物 dock、侧栏状态同步、收起/展开动效和连接器图标展示。
- [x] IM Hub 增加移动端小宠物 dock、抽屉交互和状态恢复。
- [x] Android 增加聊天活动面板、小宠物入口、消息动效和无障碍状态。
- [x] 统一连接器目录图标字段、fallback 和测试。
- [ ] 三端验收。Node 测试共 163 项通过，Android `testDebugUnitTest assembleDebug` 成功，桌面预览与手机网页均完成浏览器检查。浏览器视口固定为 987×864，未能验证窄屏布局。当前无 Android 模拟器或连接设备，APK 已构建但 Android 截图待设备可用后补验。
