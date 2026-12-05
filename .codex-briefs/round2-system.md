# 本轮增量任务：系统层收口（2026-11-21）

你（这个长期会话）上一轮已经产出：
- `system/ming-ai/ming-ai`（138 行）、`system/ming-ai/ming-ai.service`、`system/ming-ai/os.ming.AI1.service`
- `system/ming-sentinel/ming-sentinel`（152 行）、对应两个 unit
- `tests/test_ming_ai_dbus.py`、`tests/test_ming_sentinel_dbus.py`
- `system/README.md`

**先读现有代码，不要重写。** 本轮只做下面 5 件收口，优先级从高到低。

## 1. 把两个服务接进镜像构建（当前最大缺口）

实测事实（我刚核对过，2026-11-21）：
- `build_onion_os.sh` 里 `ming-sentinel` 出现 **0 次**；`ming-ai` 只有 3 次
- `modules/` 下没有任何 sentinel 安装逻辑
- 结论：**现在构建出来的镜像根本不含这两个服务**，系统层等于没交付

要求：
- 在 `modules/` 补安装逻辑，风格参照 `modules/03_desktop.sh` 里 `ming-agent-core.py` 那几行 `install -m 0755 ... /usr/local/bin/...`
- 服务实体装到 `/usr/local/lib/ming-os/`，D-Bus 激活文件装到 `/usr/share/dbus-1/services/`（`os.ming.AI1.service`、`os.ming.Sentinel1.service`）
- systemd **user** unit 装到 `/usr/lib/systemd/user/`，且**不得**出现 `WantedBy=`（按需激活，不许开机常驻；这条与现有 `ming-agent.service` 校验门同款）
- 在 `build_onion_os.sh` 加 `require_file(...)` 校验门，marker 要能证明确实装上，例如 `os.ming.Sentinel1`、`RequestPermission`、`SetPolicy`、`os.ming.AI1`
- **不许削弱、删除任何已有校验门**

## 2. 修 API key 解析（现在在真机上必然失败）

实测事实：本机 `~/.baiwork/config.json` 已经没有 `siliconflow.key`，只有 `"key_ref": "siliconflow"`；
真值在 macOS Keychain，`~/.baiwork/keys.json` 里只有指针（`{"service":"bai-work","updated_at":...}`）。
而 `system/ming-ai/ming-ai` 的 `_api_key()` 只读 `siliconflow.key` / `siliconflow.api_key`
→ **在目标机上必然返回 None，Chat 直接失败**。

要求：实现显式解析链，每一步各配一条测试：
1. 环境变量 `MING_SILICONFLOW_KEY`
2. `~/.config/ming/secrets.env`（0600，KEY=VALUE 格式）
3. `config.json` 的 `siliconflow.key`
4. 命中 `siliconflow.key_ref` 但解析不到 → 返回**明确可读的错误**（不许静默 401、不许空字符串）

`~/.baiwork/config.json` 的结构**不许改**（这是硬约束）。README 必须写清「目标机器上这把 key 从哪来、由谁写入」。

## 3. 测试必须真跑起来

本机**没装 pytest**（系统 3.9 和 3.12 都没有）。自己建 venv 或 `pip install --user pytest`，
把可复现命令写进 `system/README.md`。
**不许改断言、删测试、加 skip 来凑通过**——跑不过就修代码或在交付里说明为什么跑不了。

## 4. 补文档

`system/README.md` 需要覆盖：两个服务职责、D-Bus 接口和方法签名、systemd/D-Bus 激活方式、
key 来源、空闲 5 分钟退出在哪实现、策略库位置（`~/.config/ming/sentinel.db`）、已知限制。

## 5. 交付时必须回答

- 改动了哪些文件（按完整路径列）
- 每一项怎么验证的（贴命令 + 关键输出）
- 哪些没验证、为什么
- 需要用户拍板的决策（列出来，**不要自己拍**）

## 写入边界（防并发覆盖，硬规则）

另外两个长期会话（ming-agent、ming-browser）**此刻正在同一个仓库里改文件**，按文件分工，**越界不要动**：

- **你独占**：`system/**`、`tests/test_ming_ai_dbus.py`、`tests/test_ming_sentinel_dbus.py`
- **你建新文件**：`modules/09_ai_services.sh`（新文件，不与人冲突）
- **`build_onion_os.sh` 只做最小追加**：它现在有 browser 会话留下的未提交改动（`git diff build_onion_os.sh` 能看到 3 处 claude 风格的 apps/ming-browser 拷贝），
  **不要 revert、不要重排**，只追加你自己的：
  1. 模块清单在 `build_onion_os.sh:1188-1194` 是个**写死的数组**（01_base.sh … 07_finalize.sh），
     把 `"09_ai_services.sh"` 加进去（放 `"07_finalize.sh"` 之前）
  2. 你的 `require_file(...)` 校验门（marker：`os.ming.Sentinel1`、`RequestPermission`、`SetPolicy`、`os.ming.AI1`）
  3. 若需要把 `system/ming-ai`、`system/ming-sentinel` 拷进 chroot，注意 `prepare_chroot_scripts()` 里已经有
     `for browser_input in apps/ming-browser system/ming-ai` 这一行（别人加的），你只需补 `system/ming-sentinel`，**不要重复加 system/ming-ai 造成冲突**
- **不要动**：`modules/02_apps.sh`、`modules/03_desktop.sh`、`modules/08_settings_hub.sh`、`apps/ming-agent/**`、`apps/ming-browser/**`
- 改 `build_onion_os.sh` 前先 `git diff --stat build_onion_os.sh` 确认现状，改完 `git diff build_onion_os.sh` 只报告你自己那几 hunk

## 纪律

- **前端后端都归你**：本轮不拆前端分工，GTK4 审批对话框也由你实现并交付。
- 4GB 内存 + 机械硬盘是硬约束：不许常驻大模型进程、不许本地模型、空闲退出必须真的实现。
- 不许硬编码 API key，不许用 sudo/root 跑 user service。
- 时间是软目标（原定 2 小时），宁可超时也不许牺牲上面任何一条。
