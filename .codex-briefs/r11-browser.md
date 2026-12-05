# Round 11：侧边栏消费 seq 与错误分类 + 划词提问

背景：system 会话正在给 `Stream` 加 `seq` 与 `code`（契约见下），你这边要做消费端；
同时补一个真实使用场景：**选中网页文字直接提问**。

## 0. 契约（已冻结）
```
StreamDelta(stream_id, seq: uint32, delta)
StreamDone(stream_id, delta_count: uint32, char_count: uint32)
StreamError(stream_id, code: 'offline'|'timeout'|'auth'|'quota'|'server'|'bad_request', message)
```

## 1. 增量幂等
- 按 `seq` 去重：重复 seq 直接丢弃
- 乱序：缓存最多 8 个后续 seq，缺失则等待；连续丢失超过 3 个或 5 秒未补齐 → 结束并把已收内容标为"部分结果"
- 不许因为乱序把文本拼接错位（追加到同一个文本节点，按 seq 递增顺序）

## 2. 错误码 → 人话
把 `code` 映射成用户能懂的提示（放进常量表，测试断言映射关系）：
- `offline` → 「网络好像断了，检查一下再试」
- `timeout` → 「等太久了，重试一下」
- `auth` → 「AI 服务没登录或密钥失效，需要重新配置」
- `quota` → 「这个月的额度用完了」
- `server` → 「AI 服务暂时出问题，稍后再试」
- `bad_request` → 「这次请求发错了，换个说法试试」

## 3. 划词提问（新功能）
- `content_scripts/page.js` 取当前选中文本（限 2000 字符，超长截断并提示）
- 侧边栏提供「用选中的内容提问」按钮/入口：把选中文本作为上下文填入，用户补问题后发送
- 不收集 URL、不上报选区（隐私纪律不变）

## 4. 验收
```
/tmp/ming-verify-venv/bin/python -m pytest tests/test_ming_browser.py -q
./apps/ming-browser/build-xpi.sh && unzip -p apps/ming-browser/ming-ai.xpi manifest.json | head -c 200
DESTDIR=$(mktemp -d) ./apps/ming-browser/install.sh --image && python3 apps/ming-browser/verify-image.py "$DESTDIR"
```
至少新增：seq 重复丢弃、乱序等待、缺号降级为部分结果、六种错误码映射、选区截断。

## 纪律
- 只改 `apps/ming-browser/**`、`tests/test_ming_browser.py`、`tests/ming_browser_extension.cjs`
- 不改 `build_onion_os.sh`、`modules/**`、`apps/ming-agent/**`、`system/**`
- 硬编码 key / 收集历史 / 自建代理 → 一律禁止
