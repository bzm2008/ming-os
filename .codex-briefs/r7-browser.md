# Round 7：侧边栏状态可见性（UIX-004 / CHAT-002 的轻量对齐）

背景：对着 Muse 报告核完，浏览器侧边栏现在是"点了没反应，等一坨结果"。
Muse 的做法是把工具调用状态**用动词化人话呈现**（`Searching the web for …`、`Reading file`），
并让流式过程可见，而不是等整轮结束（UIX-004 / CHAT-002，都是 T 级证据）。

前提约束：`os.ming.AI1` 的 `Chat()` 是**一次性返回**，没有流式通道。所以本轮不许假装流式，
只做"阶段可见 + 失败可懂"。

## 要做的事

### 1. 三段状态机（而不是一个转圈）

侧边栏请求期间显示明确阶段：
- `正在读取页面…`（取标题/正文时）
- `正在思考…`（等 `os.ming.AI1` 返回）
- `正在整理结果…`（渲染答案时）
失败时给**人话**错误，别把 traceback/错误码糊给用户：
- D-Bus 不可用 → 「AI 服务还没启动，稍等一下再试」
- 断网/超时 → 「网络好像断了，检查一下再试」
- 页面读不到（chrome:// 等受限页）→ 「这个页面不让读，换个网页试试」

### 2. 可中断与可键盘操作（四五十岁用户的实际需求）

- `Esc` 关闭侧边栏
- 请求进行中可点「取消」回到空闲态（不能卡死在"思考中"）
- Tab 顺序合理、按钮 ≥44px、正文 ≥18px（这两条已做过，别回退）

### 3. 不变量（不许破）

- 不许收集浏览历史、不许上报 URL、不许自建代理
- 不许把 API key 带进扩展（AI 一律走 native host → `os.ming.AI1`）
- 扩展仍必须是 MV2 + `ming-browser@ming-os`，`build-xpi.sh` 能重新打包且 ID 不变

## 验收（要能机器跑）

- `pytest tests/test_ming_browser.py -q` 全绿，并且**新增**至少两条：
  - 状态机：三个阶段按顺序出现，取消后回到 idle
  - 错误映射：三种失败各映射到对应人话文案（不要断言具体中文？可以断言 key/枚举，
    文案放常量表里，测试断言映射关系即可）
- `./apps/ming-browser/build-xpi.sh` 重新打包成功，`unzip -p ming-ai.xpi manifest.json` 的
  `browser_specific_settings.gecko.id` 仍是 `ming-browser@ming-os`
- `python3 apps/ming-browser/verify-image.py` 对着 `DESTDIR` 暂存根仍通过

## 纪律

- 只改 `apps/ming-browser/**`、`tests/test_ming_browser.py`、`tests/ming_browser_extension.cjs`
- 不许改 `build_onion_os.sh`、`modules/**`、`apps/ming-agent/**`、`system/**`
- 交付：改动文件路径、命令+输出、没验证的和原因
