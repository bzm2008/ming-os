# Ming 前端统一体验实施计划

> **For agentic workers:** 本计划只在用户明确批准后执行。前端实现阶段按任务逐项修改、验证并保留现有后端改动。

**目标：** 统一 Ming 桌面端、网页 IM 和 Android 的主对话体验，让浅色磨砂界面、侧栏职责、输入区、执行记录、宠物状态和账户设置在三端保持一致。

**架构：** 保留现有 Pi、SCA、WebSocket、主对话和账户接口，不改变后端事件契约。桌面端和网页端分别复用各自已有 DOM/渲染逻辑，通过统一的 CSS token、状态命名和交互约定实现同构，Android 保留现有 `findViewById` id 与 Kotlin 调用路径，只调整 XML 结构、资源样式和轻量动画。

**技术栈：** Electron 原生 HTML/CSS/ES modules，网页 IM 原生 HTML/CSS/ES modules，Android XML/Kotlin、现有 AppCompat 主题和资源动画。

**参考依据：** `Muse-动态系统完全解剖.md`、`Muse-侧栏与主对话的信息分工.md`、`Muse-照抄清单.md`、`Muse-动态点子资源库.md`、`Muse-资源库全解.md`、`Muse-上下文与记忆机制.md`、`Muse-界面简洁背后的结构设计.md`。

## 全局约束

- 白色和浅灰表面为主，绿色只用于品牌、连接状态、主要操作和少量选中态。
- 主对话只显示消息、产物和需要用户确认的内容，执行步骤、工具调用、审批细节和宠物状态留在右侧活动边栏或网页对应 inspector。
- 执行记录默认显示一行摘要，点击后展开对象、结果、失败原因和时间线。
- 左右侧栏都支持收起和展开，窄窗口使用抽屉与遮罩，恢复时保留 `ming.sidebarCollapsed` 和 `ming.inspectorCollapsed`。
- 话题入口靠近发送键。原麦克风位置改为加号附件/扩展入口，语音转文字放入扩展菜单并保留现有调用逻辑。
- 记忆、侧聊等低频能力默认收起，展开后选择，键盘和大字号模式下不能发生布局遮挡。
- 消息发送使用轻量位移动画，执行状态使用 `prefers-reduced-motion` 可关闭的动画。
- 不修改 `apps/ming-agent/main.mjs`、`apps/ming-agent/lib/feed-runtime.mjs`、`apps/ming-agent/lib/feed-store.mjs`、`system/ming-ai/ming_sca.py` 以及现有测试，除非验证发现前端入口确实需要兼容性修复。

### Task 1: 统一桌面端视觉基础与输入区

**文件：**

- 修改 `apps/ming-agent/app-chat/styles.css`
- 修改 `apps/ming-agent/app-chat/index.html`
- 按需修改 `apps/ming-agent/app-chat/app.js`、`apps/ming-agent/app-chat/settings.mjs`
- 修改 `apps/ming-agent/app-chat/pet.css`、`apps/ming-agent/app-chat/pet.mjs`

**交互与产出：**

- 将颜色、边框、圆角、阴影、间距、动画时长抽为现有 CSS token 的扩展，主背景使用白色，侧栏与 inspector 使用浅灰磨砂层，绿色只保留品牌和主要状态。
- 账户与设置在侧栏底部改为同一行的两个等高操作区域，窄窗口折叠后仍可通过顶部入口访问。
- 在 composer 中把 `mic-button` 的视觉和语义改为 `add-button`，弹出附件、语音、记忆、侧聊等扩展菜单。保留 `mic-button` 兼容选择器或由 `app.js` 绑定新的按钮 id，确保语音转文字仍能调用。
- 将话题入口放到发送按钮左侧，默认显示为紧凑按钮。记忆和侧聊选项放进可折叠的扩展面板。
- 为消息、执行摘要、侧栏展开收起、composer 菜单和 pet 状态切换增加 CSS 动画，并添加 `@media (prefers-reduced-motion: reduce)` 覆盖。
- 确保 `:root.large`、1366×768、窄窗口和键盘 focus-visible 下文本、按钮和输入区不重叠。

**验证：**

- 使用现有桌面启动命令打开首页，检查新建会话、切换会话、发送、停止、话题、附件菜单、语音转文字、右栏折叠和账户/设置弹窗。
- 用浏览器或 Electron 截图检查浅色主题、系统暗色主题、大字号和窄窗口。

### Task 2: 统一桌面端活动边栏、动态和资源入口

**文件：**

- 修改 `apps/ming-agent/app-chat/workspace-view.mjs`
- 修改 `apps/ming-agent/app-chat/conversation.mjs`
- 修改 `apps/ming-agent/app-chat/pet.mjs`、`apps/ming-agent/app-chat/pet.css`
- 按需修改 `apps/ming-agent/app-chat/reactions.mjs`、`apps/ming-agent/app-chat/reactions.css`
- 修改 `apps/ming-agent/app-chat/styles.css`

**交互与产出：**

- 右侧活动边栏以“宠物状态 + 当前摘要 + 可展开步骤”的顺序呈现执行过程，默认只显示一行“正在创建记账本”一类的摘要。
- 工具调用、审批等待、批准、拒绝、超时、失败、断网和完成状态使用统一状态样式，宠物动作随 `idle/thinking/working/waiting/completed/failed` 以及 image/video/notification/research/code 任务类型切换。
- 动态、点子、资源库继续保留一级入口，但主对话只承载打开后的具体内容和需要用户确认的动作，列表使用紧凑行式布局，避免卡片嵌套。
- 为动态条目保留阅读、喜欢、讨论、追问来源等操作入口，资源详情和产物打开动作使用明确的单一操作按钮。
- 表情和反应系统只增强现有消息操作，不把装饰性表情塞进主输入区或执行摘要。

**验证：**

- 使用模拟运行事件覆盖执行中、等待授权、批准、拒绝、失败、取消、完成六种状态。
- 检查活动摘要展开后仍能滚动，主对话消息不被执行步骤挤压。

### Task 3: 网页 IM 同构与移动端抽屉体验

**文件：**

- 修改 `apps/ming-agent/im-hub/public/index.html`
- 修改 `apps/ming-agent/im-hub/public/app.js`
- 修改 `apps/ming-agent/im-hub/public/conversation-state.mjs`
- 修改 `apps/ming-agent/im-hub/public/pet.css`、`apps/ming-agent/im-hub/public/pet.mjs`
- 修改网页端对应 CSS 文件（以 `rg` 定位实际样式入口）

**交互与产出：**

- 让网页端与桌面端保持同一主对话、会话切换、SCA 账户、模型、套餐/用量、远程主机状态、动态、点子、资源库、活动和宠物能力。
- 输入区改为加号扩展按钮、话题按钮、语音入口和发送按钮的同一组布局，保留移动端足够点击区域。
- 左右侧栏在桌面使用可收起分栏，在移动端使用抽屉和遮罩，动画结束后同步 `aria-expanded`、焦点和滚动位置。
- 主消息采用微信式左右气泡，发送中显示轻量状态动画，断线恢复时保留已收到的文字和活动状态。
- 右侧 inspector 继续显示执行步骤和宠物，主对话不重复渲染完整工具日志。

**验证：**

- 启动 `apps/ming-agent/im-hub` 的现有开发命令，测试未登录、SCA 登录、刷新恢复、WebSocket 断线、移动宽度和桌面宽度。
- 验证 `hello` 能进入主对话并收到响应，模型切换和用量刷新不会改变会话归属。

### Task 4: Android XML 视觉同构与动效

**文件：**

- 修改 `apps/ming-agent/android/app/src/main/res/layout/activity_main.xml`
- 修改 `apps/ming-agent/android/app/src/main/res/values/styles.xml`
- 新增或修改 `apps/ming-agent/android/app/src/main/res/values/colors.xml`
- 新增或修改 `apps/ming-agent/android/app/src/main/res/drawable/` 中的圆角背景、气泡和状态 drawable
- 新增或修改 `apps/ming-agent/android/app/src/main/res/animator/` 中的消息发送、面板展开和状态切换动画
- 仅在确有需要时修改 `apps/ming-agent/android/app/src/main/kotlin/systems/ming/assistant/MainActivity.kt`

**交互与产出：**

- 保留现有所有 view id，包括登录、主对话、模型、用量、会话、停止、消息和设置入口，避免破坏 Kotlin 逻辑。
- 将顶部字号与设置按钮调整为并排紧凑操作，账户和主机状态使用浅色面板，绿色仅做状态和主要按钮强调。
- 为用户与助手消息提供左右气泡，为发送、停止、运行中、错误和完成状态提供可读的状态样式。
- 用现有 Android 动画资源实现消息加入、面板展开、侧栏/活动区域切换，系统减少动效时尊重平台设置。
- 保持套餐用量进度条、模型选择、自动连接主机和重新登录路径可用。

**验证：**

- 在已安装的 JDK 17、Gradle 8.14.3、Android SDK 35 环境执行 `./gradlew assembleDebug`。
- 使用 adb 或现有 Android 验证流程检查登录、主对话、模型切换、用量、停止、会话切换、大字号和旋转/窄屏布局。

### Task 5: 三端回归与前端交付检查

**文件：**

- 仅修改前述三端文件产生的必要快照或测试辅助文件

**验证步骤：**

- 桌面端运行现有 lint、单元测试或启动脚本，记录首页、审批、成果、侧栏收起三张截图。
- 网页端运行现有 npm test/build 命令，检查桌面和移动 viewport 的无溢出、无空白主区域和可恢复断线。
- Android 运行 `./gradlew test` 和 `./gradlew assembleDebug`，保留构建产物路径和失败日志。
- 对比确认后端未提交改动仍在工作树中，执行 `git diff --stat` 和 `git status --short`。
- 发现协议或后端问题时只记录并单独修复，不在纯前端重构中改变 Pi/SCA 事件契约。

## 执行顺序

1. 用户批准本计划。
2. 完成 Task 1 并验证桌面基础与输入区。
3. 完成 Task 2 并验证活动边栏、宠物、动态和资源入口。
4. 完成 Task 3 并验证网页 IM 桌面/移动布局。
5. 完成 Task 4 并验证 Android 构建与交互。
6. 完成 Task 5，汇总截图、构建结果和仍需后端单独处理的问题。

## 明确不包含

- 不调用 Gemini、Codex 子代理或其他模型修改前端。
- 不重新设计 Pi/SCA 后端协议，不更换模型服务，不修改生产套餐或额度来源。
- 不加入悬浮宠物窗口，宠物只保留在右侧活动边栏。
