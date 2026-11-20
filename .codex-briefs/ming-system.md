# Ming OS 系统层开发：ming-ai 和 ming-sentinel D-Bus 服务

## 背景

Ming OS 是 Debian 13 (trixie) 桌面系统，目标机器 4GB 内存 + 机械硬盘。六个核心应用（个人助理、浏览器、应用商店、Papyrus、录屏剪辑、金融应用）都需要调用系统层的两个服务：

1. **ming-ai**：AI 模型服务，D-Bus 接口 `os.ming.AI1`
2. **ming-sentinel**：权限服务，D-Bus 接口 `os.ming.Sentinel1`

## 你的任务

实现这两个 D-Bus 服务的第一版。

### ming-ai (os.ming.AI1)

**职责**：
- 统一管理 SiliconCloud API 调用（读取 ~/.baiwork/config.json 的 siliconflow key）
- 按需启动，空闲退出（4GB 底线，不能常驻）
- 断网时降级提示
- 配额管理（SCA 免费用户限制待定，先做成可配置）

**D-Bus 接口规范**：
- Object path: `/os/ming/AI1`
- Interface: `os.ming.AI1`
- 方法：
  - `Chat(prompt: string, options: dict) -> response: string`
    - options 包含：model（默认 Qwen/Qwen3.5-4B）、max_tokens、temperature
  - `CheckQuota() -> (remaining: int, limit: int)`
  - `GetStatus() -> (connected: bool, error_message: string)`

**技术栈**：
- Python 3.11+ + dbus-python（或 pydbus）
- 调用 SiliconCloud `/v1/chat/completions`
- systemd user service，Type=dbus，按需激活
- 空闲 5 分钟后自动退出

### ming-sentinel (os.ming.Sentinel1)

**职责**：
- 独立于应用进程的权限审批
- 审批队列
- 授权粒度：一次性 / 会话级 / 任务级 / 限时 / 永久

**D-Bus 接口规范**：
- Object path: `/os/ming/Sentinel1`
- Interface: `os.ming.Sentinel1`
- 方法：
  - `RequestPermission(operation: string, details: dict) -> (approved: bool, modified_args: dict)`
    - operation 如 'bash.exec'、'file.write'、'file.delete'
    - details 包含 command、path、reason
    - 返回 approved=true/false，modified_args 是审批后修改的参数（PERM-003）
  - `SetPolicy(scope: string, operation: string, action: string) -> success: bool`
    - scope: 'once' / 'session' / 'task' / 'timed' / 'forever'
    - action: 'allow' / 'deny' / 'ask'

**技术栈**：
- Python 3.11+ + dbus-python
- GTK4 审批对话框（zenity 备用）
- systemd user service，Type=dbus
- 策略存储在 ~/.config/ming/sentinel.db（SQLite）

## 交付标准

1. **代码结构**（在本仓库内）：
   - `system/ming-ai/` — 服务代码 + systemd unit 模板
   - `system/ming-sentinel/` — 服务代码 + systemd unit 模板
   - 每个服务一个独立的 Python 脚本（可执行）

2. **systemd 集成**：
   - 提供 `.service` 文件模板，放在各自目录下
   - 用户会话服务（--user），不是系统服务
   - 支持 D-Bus 激活

3. **测试脚本**：
   - `tests/test_ming_ai_dbus.py` — pytest 测试 D-Bus 接口
   - `tests/test_ming_sentinel_dbus.py`
   - 能在开发机跑通（mock SiliconCloud API）

4. **文档**：
   - `system/README.md` — 部署说明和接口文档

## 禁止事项

- ❌ 不要改 ~/.baiwork/config.json 的结构
- ❌ 不要在服务里硬编码 API key
- ❌ 不要用 sudo 或 root 权限运行用户会话服务
- ❌ 不要常驻大模型进程（4GB 底线）
- ❌ ming-ai 不要实现本地模型（只走 SiliconCloud）

## 参考资料

- Muse 报告（~/Documents/deepseek-harness/default-workspace/muse-frontend-study/Muse-研究报告-Agent版.md）
  - PERM-001：权限判定独立于 agent 进程
  - PERM-003：审批支持"修改后放行"
  - PERM-007：摩擦非均匀（只读不停，不可逆动作停顿）
- 硅基流动文档：https://docs.siliconflow.cn/api-reference/chat-completions/create
- D-Bus Python 教程：https://dbus.freedesktop.org/doc/dbus-python/

## 验收

完成后运行：
```bash
cd ~/ming-os
python3 -m pytest tests/test_ming_ai_dbus.py tests/test_ming_sentinel_dbus.py -v
```

全部通过后告诉我。如果有技术决策需要确认，先列出来问我。

**时间目标：2 小时内完成第一版**
