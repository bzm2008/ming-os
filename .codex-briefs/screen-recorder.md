# 录屏剪辑工具：DogSC Linux 移植

## 背景

DogSC 是一个 macOS 屏幕录制和剪辑工具（Swift + AVFoundation + MLT），需要移植到 Ming OS（Debian 13 + Linux）。

**已克隆的源码**：`/tmp/dogsc`（MIT 许可证）

## 你的任务

**实现 DogSC 的 Linux 移植方案和核心功能**

### 1. 技术栈替换

**macOS → Linux 映射**：

| macOS 技术 | Linux 替代 | 用途 |
|---|---|---|
| AVFoundation | PipeWire + X11/Wayland | 屏幕/摄像头/音频捕获 |
| AVAssetWriter | ffmpeg libavformat/libavcodec | 视频编码输出 |
| MLT Framework | MLT Framework (Linux 原生) | 视频编辑时间线 |
| AVSpeechSynthesis | Whisper (OpenAI) | 语音转字幕 |
| WebKit | WebKitGTK | HTML 特效渲染 |
| SwiftUI | GTK4 + Python | UI 界面 |

### 2. 核心功能移植

**优先级 P0（必须实现）**：

#### 2.1 屏幕录制
- PipeWire 捕获屏幕（支持 Wayland + X11）
- ffmpeg 编码为 MP4（H.264 + AAC）
- 录制控制（开始/暂停/停止）
- 实时预览窗口

#### 2.2 基础剪辑
- MLT 时间线（裁剪/拼接/删除片段）
- 导出视频（MP4/WebM）

**优先级 P1（基础版可选）**：
- 字幕生成（Whisper 调用 SiliconCloud API）
- 简单特效（淡入淡出/文字叠加）

**优先级 P2（后续迭代）**：
- 运动追踪（OpenCV）
- HTML 特效层（WebKitGTK 离屏渲染）
- MCP 集成

### 3. 代码结构

**目标位置**：`apps/ming-recorder/`

**模块划分**（参考 DogSC 三模块）：

```
apps/ming-recorder/
├── main.py                      # GTK4 主程序
├── lib/
│   ├── capture.py               # PipeWire 屏幕捕获
│   ├── encoder.py               # ffmpeg 编码
│   ├── timeline.py              # MLT 剪辑时间线
│   ├── whisper_client.py        # 字幕生成
│   └── effects.py               # 特效渲染
├── ui/
│   ├── recorder_window.ui       # 录制窗口（Glade）
│   ├── editor_window.ui         # 编辑窗口
│   └── preview.py               # 预览控件
├── tests/
│   ├── test_capture.py
│   ├── test_encoder.py
│   └── test_timeline.py
└── README.md
```

### 4. 关键实现细节

#### 4.1 PipeWire 屏幕捕获

```python
import gi
gi.require_version('Gst', '1.0')
from gi.repository import Gst

# PipeWire 管道
pipeline = Gst.parse_launch(
    'pipewiresrc ! videoconvert ! x264enc ! mp4mux ! filesink location=output.mp4'
)
```

#### 4.2 ffmpeg 编码

```python
import ffmpeg

stream = ffmpeg.input('pipe:', format='rawvideo', pix_fmt='rgb24', s='1920x1080')
stream = ffmpeg.output(stream, 'output.mp4', vcodec='libx264', acodec='aac')
ffmpeg.run(stream, pipe_stdin=True)
```

#### 4.3 MLT 时间线

```python
import mlt7 as mlt

# 创建时间线
profile = mlt.Profile()
tractor = mlt.Tractor(profile)

# 添加片段
clip = mlt.Producer(profile, 'clip1.mp4')
tractor.insert_track(clip, 0)
```

#### 4.4 Whisper 字幕（调用 SiliconCloud）

```python
# 参考 system/ming-ai/lib/siliconcloud.py
# 或使用 bai stt 命令行工具
import subprocess
result = subprocess.run(['bai', 'stt', 'audio.m4a'], capture_output=True)
transcript = result.stdout.decode()
```

### 5. 依赖安装

**Debian 包**：
```bash
apt-get install -y \
    pipewire \
    gstreamer1.0-pipewire \
    libmlt7 mlt7-tools \
    python3-mlt7 \
    ffmpeg \
    libwebkit2gtk-4.1-dev \
    python3-gi \
    gir1.2-gtk-4.0
```

**Python 包**：
```bash
pip3 install ffmpeg-python opencv-python
```

### 6. 内存约束

**4GB 机器约束**：
- 录制时内存峰值：~300 MiB（PipeWire 缓冲 + 编码）
- 剪辑时内存峰值：~500 MiB（MLT 时间线 + 预览）
- 不要同时开编辑器和浏览器

### 7. DogSC 源码参考

**已克隆路径**：`/tmp/dogsc`

**关键文件**：
- `/tmp/dogsc/DogSCApp/`：SwiftUI 界面（参考交互逻辑）
- `/tmp/dogsc/RecorderCore/`：录制核心（AVFoundation → PipeWire）
- `/tmp/dogsc/DogSCMCP/`：MCP 集成（P2 优先级）

**不要**：
- 直接移植 Swift 代码（改用 Python + GTK4）
- 依赖 macOS 特有 API

## 交付标准

1. **P0 功能实现**（屏幕录制 + 基础剪辑）
2. **代码位置**：`apps/ming-recorder/`
3. **测试通过**：`pytest tests/test_ming_recorder_*.py`
4. **README.md**：
   - 依赖安装
   - 运行方式
   - 与 DogSC 的功能对比
   - 已知限制（P1/P2 功能）

**时间目标：6 小时完成 P0 功能**
