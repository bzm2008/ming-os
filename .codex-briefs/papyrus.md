# Papyrus PDF 编辑器开发

## 背景

Papyrus 是 Ming OS 的 PDF/Office 文档编辑器，面向四五十岁小白用户。产品原则：**不自研办公内核**，基于成熟方案集成。

## 你的任务

**实现 PDF 编辑器的技术方案选型和核心功能**

### 1. 技术方案选型

**两个候选方案**：

#### 方案 A：PDF.js + Canvas
- 优点：纯 Web 技术，跨平台，易于集成 AI 功能
- 缺点：大文件性能、复杂编辑能力有限

#### 方案 B：Poppler + Qt
- 优点：原生性能好，编辑能力强
- 缺点：内存占用高（4GB 约束），开发周期长

**你需要**：
1. 对比两个方案的内存占用（4GB 机器约束）
2. 评估编辑能力（文字提取/标注/简单编辑 vs 完整编辑）
3. 给出推荐方案并说明理由

### 2. 核心功能实现

**必须实现**：
- PDF 查看（缩放/旋转/跳转）
- 文字提取和搜索
- AI 标注和摘要（调用 `os.ming.AI1` D-Bus 接口）
- 简单编辑（高亮/批注/文字框）

**可选（方案 B）**：
- 表单填写
- 页面操作（拆分/合并/删除）

### 3. 代码结构

**目标位置**：`apps/papyrus/`

**参考现有应用结构**：
- `apps/ming-agent/`：Pi 扩展模式
- `apps/ming-browser/`：Firefox 集成
- `apps/ming-store.py`：GTK4 Python 应用

**必须包含**：
- `papyrus-main.py`（主程序）
- `lib/pdf-core.py`（PDF 核心）
- `lib/ai-integration.py`（AI 调用）
- D-Bus 权限声明（调用 `os.ming.Sentinel1`）
- 测试：`tests/test_papyrus_*.py`

### 4. AI 功能集成

**调用 ming-ai**：
```python
import dbus
bus = dbus.SessionBus()
ai = bus.get_object('os.ming.AI1', '/os/ming/AI1')

# 文档摘要
response = ai.Chat('总结这段 PDF 内容：...', dbus_interface='os.ming.AI1')

# 流式提取关键信息
stream_id = ai.Stream('提取这份合同的关键条款', dbus_interface='os.ming.AI1')
# 监听 StreamDelta 信号
```

**权限审批**：
- 读取 PDF 文件：需要 `os.ming.Sentinel1.RequestPermission`
- AI 调用：已由 ming-ai 处理

### 5. 内存约束

**4GB 机器可用内存分配**：
- 系统底层：~500 MiB
- 桌面和 Dock：~200 MiB
- ming-ai 服务：~100 MiB
- 留给 Papyrus：**~600-800 MiB**

**你需要**：
- 测试方案 A 和方案 B 的实际内存占用
- 大文件（50MB+）的加载策略（分页/流式）

## 交付标准

1. **技术方案选型报告**（内存/性能/开发周期对比）
2. **核心代码实现**（`apps/papyrus/`）
3. **测试通过**（`pytest tests/test_papyrus_*.py`）
4. **README.md**（安装依赖、运行方式、已知限制）

**时间目标：4 小时完成选型 + 基础实现**
