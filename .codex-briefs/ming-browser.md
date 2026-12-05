# Ming 浏览器开发 — Firefox ESR + AI 层

## 背景

Ming OS 的 AI 浏览器基于 Firefox ESR 二次开发（用户要求，理由是 Chrome 太重）。

**技术方案**：
- Firefox ESR + 企业策略 + 自研扩展（不硬分叉，避免跟进安全补丁）
- AI 能读取和分析页面内容
- 调用系统层 `os.ming.AI1` D-Bus 服务

## 你的任务

实现 Firefox ESR 配置 + AI 扩展的第一版。

### 第 1 步：Firefox ESR 基础配置（目标：30 分钟）

1. 创建 Firefox 企业策略配置文件
2. 禁用不必要的 Firefox 服务（Pocket、推荐等）
3. 预配置中文语言包和搜索引擎（百度、必应）

**文件结构**：
- `~/ming-os/apps/ming-browser/firefox-policy.json` — 企业策略
- `~/ming-os/apps/ming-browser/user.js` — 用户偏好设置

**参考**：
- Firefox 企业策略：https://github.com/mozilla/policy-templates

### 第 2 步：AI 扩展开发（目标：2 小时）

实现 Firefox WebExtension，功能：

**核心功能**：
1. **页面内容提取**：
   - 提取当前页面的文本内容
   - 提取页面截图（用于视觉理解）
   - 提取页面元数据（标题、URL、摘要）

2. **AI 交互面板**：
   - 侧边栏形式的对话界面
   - 能向 AI 提问关于当前页面的内容
   - 能执行 AI 建议的操作（如填充表单）

3. **D-Bus 集成**：
   - 通过 Native Messaging 调用系统层 `os.ming.AI1`
   - 处理断网降级（显示离线提示）

**技术栈**：
- WebExtension Manifest V2（Firefox 仍支持）
- Native Messaging（扩展 ↔ Python 脚本 ↔ D-Bus）
- 简单的 HTML/CSS/JS 对话界面

**文件结构**：
- `~/ming-os/apps/ming-browser/extension/` — WebExtension 代码
  - `manifest.json`
  - `sidebar/` — AI 对话侧边栏
  - `content_scripts/` — 页面内容提取
  - `background.js` — 后台脚本
- `~/ming-os/apps/ming-browser/native-host/` — Native Messaging 宿主（Python）

### 第 3 步：桌面集成（目标：1 小时）

1. 创建 `.desktop` 文件（应用图标和启动项）
2. 配置默认浏览器设置
3. 集成到 Ming OS 应用菜单

**文件结构**：
- `~/ming-os/apps/ming-browser/ming-browser.desktop`
- `~/ming-os/apps/ming-browser/icons/` — 应用图标

## 交付标准

1. **代码结构**：
   - `~/ming-os/apps/ming-browser/` — 完整浏览器配置和扩展
   - 能在 Debian 13 上安装和运行

2. **测试脚本**：
   - `~/ming-os/tests/test_ming_browser.py` — 测试扩展功能
   - 测试 Native Messaging 通信
   - 测试 D-Bus 调用

3. **文档**：
   - `~/ming-os/apps/ming-browser/README.md` — 安装和配置说明
   - 包含用户使用指南（如何启用 AI 侧边栏）

## 禁止事项

- ❌ 不要硬分叉 Firefox（只用企业策略和扩展）
- ❌ 不要在扩展里硬编码 API key
- ❌ 不要实现自己的网络代理或过滤
- ❌ 不要收集用户浏览历史（隐私优先）

## 验收

完成后运行：
```bash
cd ~/ming-os
python3 -m pytest tests/test_ming_browser.py -v
# 手动测试：启动浏览器，打开侧边栏，测试 AI 对话
```

全部通过后告诉我。

**时间目标：3.5 小时内完成**
