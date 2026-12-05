# Ming Agent 阶段 1：Pi 基础环境

## 背景

Ming Agent 是 Ming OS 的个人助理，基于 earendil-works/pi 项目开发。

**Pi 项目**：
- 最小化、可扩展的 agent harness
- TypeScript + Node.js 22.19+
- 安装：`curl -fsSL https://pi.dev/install.sh | sh`

## 你的任务

**阶段 1：安装和配置 Pi 基础环境（目标：30 分钟）**

1. 在 `~/ming-os/apps/ming-agent/` 安装 Pi
2. 配置 `.pi/settings.json` 连接 SiliconCloud API
   - 读取 ~/.baiwork/config.json 的 siliconflow key
   - 配置 model 为 Qwen/Qwen3.5-4B
3. 测试基础对话能否正常工作

## 交付标准

**代码结构**：
- `~/ming-os/apps/ming-agent/` — Pi 安装目录
- `~/ming-os/apps/ming-agent/.pi/settings.json` — 配置文件

**测试脚本**：
- `~/ming-os/tests/test_ming_agent_pi_install.py` — 测试 Pi 安装
- `~/ming-os/tests/test_ming_agent_pi_config.py` — 测试配置读取

**文档**：
- `~/ming-os/apps/ming-agent/README.md` — 安装说明

## 验收

完成后运行：
```bash
cd ~/ming-os
python3 -m pytest tests/test_ming_agent_pi_*.py -v
```

全部通过后告诉我。

**时间目标：30 分钟完成**
