# Round 4：真实对话已通，但有个 provider 匹配警告（Lead 派单，短任务）

## 先说好消息（这就是你要的证据）

我把依赖装好后，**在宿主上真跑了一次真实对话**：

```
$ cd apps/ming-agent && ./bin/pi --print '只回复 MING_OK'
Warning: No models match pattern "ming-siliconcloud/*"
MING_OK
```

结论：**Pi → SiliconCloud 的端到端链路是通的**，Keychain 解析成功，模型真的回了话。
你上一轮报告里「真实对话未发出请求」这条现在可以更新成「已实测通过」。

## 但有个缺陷要你查清

那条 `Warning: No models match pattern "ming-siliconcloud/*"` 来自 `bin/launch.mjs:70-73`：

```js
run(['--offline', ..., '--provider', settings.defaultProvider,
  '--model', settings.defaultModel, '--models', `${settings.defaultProvider}/*`, ...])
```

而 `lib/siliconcloud.mjs` 生成的 `models.json` 形状是
`{ providers: { "ming-siliconcloud": { baseUrl, api, apiKey, models: [{id: "Qwen/Qwen3.5-4B", ...}] } } }`。

我只接受两种结果之一，**不许含糊**：

**A. 这是个真 bug** → 修掉：警告消失，且能证明请求确实发往 `ming-siliconcloud` 的
`Qwen/Qwen3.5-4B`（不是静默回退到别的 provider/model）。修法可能是
`--models` 用 `provider/model` 形式、或 `--model` 改为带 provider 前缀、或 models.json 的
provider 键要与 pi 的解析预期一致——你自己查 pi 1.6.0 的 models.json 规范（读
`node_modules/@earendil-works/pi-coding-agent` 里的实现，别猜）。

**B. 这是无害噪音** → 给出证据（读 pi 源码指出这条 warning 的触发条件，说明为什么最后仍命中正确模型），
然后在 README 里写明「该警告可忽略」并加一条回归断言（例如测试里断言
`models.json.providers[settings.defaultProvider].models[0].id === settings.defaultModel`）。

**无论 A 还是 B，都要防住这个失败模式**：以后如果 provider 名字或模型名对不上，
用户/构建方必须能立刻发现，而不是"看起来能跑但偷偷用了别的模型"。

## 顺带两件小事

1. **更新报告**：`ROUND-2-REPORT.md`（或新建 ROUND-4）加点：真实对话已由 Lead 实测通过（贴上面那段输出），
   以及本轮的结论。
2. **别动别人的文件**：`build_onion_os.sh`、`modules/02_apps.sh`、`modules/09_ai_services.sh`、
   `apps/ming-browser/**`、`system/**` 一律不碰。你只碰 `apps/ming-agent/**` 和
   `tests/test_ming_agent_*.py`。

## 交付格式

- 你选了 A 还是 B，依据是什么（带 pi 源码路径/行号）
- 改动文件完整路径
- 验收命令 + 关键输出（必须包含再跑一次 `./bin/pi --print '只回复 MING_OK'` 的输出）
- 没验证的和原因
