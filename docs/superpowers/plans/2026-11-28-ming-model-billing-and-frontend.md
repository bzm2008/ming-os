# Ming 模型计费与前端体验 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让无套餐用户仍能看到可按量使用的模型与清晰价格，额度不足时得到可操作的错误提示，并把 Muse 风格的主对话、子代理活动、消息表情和磨砂视觉整理成一份待批准的前端改造计划。

**Architecture:** SCA 上游模型目录由站点返回计费元数据，Ming broker 只投影安全字段并保持旧字段兼容。桌面 Node 层保留模型计费信息和统一错误码，前端在同一会话中分别渲染主代理与 activity 子代理段。消息表情沿用现有 reaction store，增加跨端事件同步后再接入 UI。

**Tech Stack:** Python `aiohttp` broker、Node.js ESM、Electron HTML/CSS/JS、SQLite reaction store、Node `node:test`、Python `pytest`。

**Spec:** `/Users/mac/Documents/deepseek-harness/default-workspace/muse-frontend-study/Muse-主对话与子代理架构.md` 及本轮用户需求。

## Global Constraints

- 保留 `/Users/mac/ming-os` 工作树中所有既有用户改动和未跟踪文件。
- 不把免费档的 Auto 映射成唯一可见模型，按量模型在无套餐时也要可选并显示计费方式。
- 价格字段只显示站点实际返回的 `billing_mode`、`input_price`、`output_price`、`call_price`，不在客户端猜测单位。
- 额度、审批、工具结果和完成状态以运行时响应为准。
- 前端修改必须先获用户批准，批准后使用 Astra 子代理执行并在本地验证。

---

### Task 1: SCA broker model metadata projection

**Files:**
- Modify: `/Users/mac/ming-os/system/ming-ai/ming_sca.py:303-319`
- Test: `/Users/mac/ming-os/tests/test_ming_sca.py`

**Interfaces:**
- Consumes `/software-auto/v1/models` entries containing `billing_mode`, `input_price`, `output_price`, `call_price`, `last_error`.
- Produces public model objects with bounded `billingMode`, `inputPrice`, `outputPrice`, `callPrice`, and `lastError` fields while preserving `id`, `name`, `available`, and `contextTokens`.

- [ ] **Step 1: Write the failing test**

```python
def test_public_models_preserves_billing_metadata_without_private_fields():
    value = {"data": [{
        "id": "glm-5.3", "display_name": "GLM 5.3", "available": True,
        "context_tokens": 131072, "billing_mode": "credit",
        "input_price": 0.004, "output_price": 0.016, "call_price": None,
        "last_error": None, "secret": "drop",
    }]}
    assert public_models(value) == [{
        "id": "glm-5.3", "name": "GLM 5.3", "available": True,
        "contextTokens": 131072, "billingMode": "credit",
        "inputPrice": 0.004, "outputPrice": 0.016,
    }]
```

- [ ] **Step 2: Run test to verify it fails**

Run `pytest tests/test_ming_sca.py -k public_models -q`.

Expected failure because `public_models` currently drops billing fields.

- [ ] **Step 3: Write minimal implementation**

Add bounded numeric projection for the three price fields, copy `billing_mode` to `billingMode`, and copy a short `last_error` string only when present. Reject booleans, non-finite numbers, oversized values, and control characters.

- [ ] **Step 4: Run test to verify it passes**

Run `pytest tests/test_ming_sca.py -k public_models -q` and then the full Python test module.

- [ ] **Step 5: Commit**

```bash
git add system/ming-ai/ming_sca.py tests/test_ming_sca.py
git commit -m "fix: expose safe SCA model billing metadata"
```

### Task 2: Preserve model metadata through Node account and desktop IPC

**Files:**
- Modify: `/Users/mac/ming-os/apps/ming-agent/lib/sca-account.mjs:180-200`
- Modify: `/Users/mac/ming-os/apps/ming-agent/app-chat/main.mjs:178-184`
- Test: `/Users/mac/ming-os/tests/ming_sca_client.test.mjs`

**Interfaces:**
- Consumes broker fields `billingMode`, `inputPrice`, `outputPrice`, `callPrice`, `lastError`.
- Produces `account.models[]` with the same bounded metadata for desktop model selectors and settings views.

- [ ] **Step 1: Write the failing test**

```js
test('account model catalog keeps pay-as-you-go metadata for free users', async () => {
  const account = createScaAccount({connect: async () => jsonResponse({
    loggedIn: true, plan: {key: 'free'}, models: [{
      id: 'glm-5.3', name: 'GLM 5.3', available: true,
      billingMode: 'credit', inputPrice: 0.004, outputPrice: 0.016,
    }],
  })});
  assert.deepEqual((await account.getAccount()).models[0].billingMode, 'credit');
});
```

- [ ] **Step 2: Run test to verify it fails**

Run `node --test tests/ming_sca_client.test.mjs` and confirm the metadata is missing.

- [ ] **Step 3: Write minimal implementation**

Whitelist the four billing fields and `lastError` in `publicAccount`, without changing the existing model ID migration behavior until the frontend explicitly chooses a model.

- [ ] **Step 4: Run test to verify it passes**

Run the focused Node test, then the complete Ming Node test suite.

- [ ] **Step 5: Commit**

```bash
git add apps/ming-agent/lib/sca-account.mjs apps/ming-agent/app-chat/main.mjs tests/ming_sca_client.test.mjs
git commit -m "fix: retain SCA payg model metadata in desktop account state"
```

### Task 3: Normalize quota and payment errors

**Files:**
- Modify: `/Users/mac/ming-os/apps/ming-agent/lib/sca-account.mjs`
- Modify: `/Users/mac/ming-os/apps/ming-agent/android/app/src/main/kotlin/systems/ming/assistant/MingScaClient.kt`
- Test: `/Users/mac/ming-os/tests/ming_sca_client.test.mjs`
- Test: `/Users/mac/ming-os/apps/ming-agent/android/app/src/test/**`

**Interfaces:**
- Consumes broker HTTP codes `401`, `403`, `409`, `429`, `503` and error codes in JSON bodies.
- Produces stable public codes `auth`, `expired`, `denied`, `conflict`, `quota`, `software_tools_unavailable`, with user-readable payment guidance.

- [ ] **Step 1: Write the failing test**

```js
test('maps payg exhaustion to actionable quota guidance', async () => {
  await assert.rejects(requestModel({status: 429, body: {error: {code: 'quota'}}}), error => {
    assert.equal(error.code, 'quota');
    assert.match(error.message, /按量|额度|充值/u);
    return true;
  });
});
```

- [ ] **Step 2: Run test to verify it fails**

Run the focused Node and Android unit tests. The existing mapping either reports a generic failure or treats all bearer 403 responses as expired login.

- [ ] **Step 3: Write minimal implementation**

Map body error codes before HTTP status fallbacks. Only `401` with `expired` or an explicit token-expiry challenge becomes `expired`; preserve `denied` for authorization and `quota` for exhausted balance/rate limits. Add Android handling for `409`, `429`, and `503` without exposing tokens.

- [ ] **Step 4: Run test to verify it passes**

Run Node tests, Android JVM tests with the installed Gradle toolchain, and existing Python tests.

- [ ] **Step 5: Commit**

```bash
git add apps/ming-agent/lib/sca-account.mjs apps/ming-agent/android tests/ming_sca_client.test.mjs
git commit -m "fix: distinguish SCA auth denial and payg quota errors"
```

### Task 4: Frontend approval plan

**Files after approval:**
- Modify: `/Users/mac/ming-os/apps/ming-agent/app-chat/index.html`
- Modify: `/Users/mac/ming-os/apps/ming-agent/app-chat/main.mjs`
- Modify: `/Users/mac/ming-os/apps/ming-agent/app-chat/workspace-view.mjs`
- Modify: `/Users/mac/ming-os/apps/ming-agent/app-chat/styles.css`
- Modify: `/Users/mac/ming-os/apps/ming-agent/app-chat/reactions.mjs`
- Modify: `/Users/mac/ming-os/apps/ming-agent/app-chat/reactions.css`
- Modify: `/Users/mac/ming-os/apps/ming-agent/android/app/src/main/res/layout/activity_main.xml`
- Modify: `/Users/mac/ming-os/apps/ming-agent/android/app/src/main/java/**`

**Interfaces:**
- Consumes model billing metadata, quota state, activity events, agent IDs/depth, reaction snapshots, and existing feed records.
- Produces a single main thread with collapsible MAIN/SUBAGENT activity sections, model rows that show price text for pay-as-you-go models, actionable quota states, message-level emoji reactions for both actors, and restrained light/dark frosted surfaces.

- [ ] **Step 1: Approve this frontend scope before code changes.**
- [ ] **Step 2: Use an Astra frontend subagent to implement desktop, web, and Android presentation changes.**
- [ ] **Step 3: Add focused DOM/Android tests for model rows, activity grouping, reaction toggles, and collapsed/expanded states.**
- [ ] **Step 4: Verify screenshots and keyboard flows at 1366×768 and Android narrow width.**

## Self-review

- Model metadata, free-plan visibility, pay-as-you-go guidance, and Muse activity/reaction concepts each have an explicit task.
- Existing account model migration remains covered and is not removed from the plan.
- Frontend implementation is intentionally gated at Task 4 because the user asked for a plan before UI edits.
