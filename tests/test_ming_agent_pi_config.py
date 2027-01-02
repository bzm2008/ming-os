import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1] / "apps" / "ming-agent"


def node(source, *args):
    return subprocess.run(
        ["node", "--input-type=module", "-e", source, *map(str, args)],
        cwd=ROOT, check=True, text=True, capture_output=True,
    ).stdout


@pytest.mark.parametrize("value", ["test-only", {"key": "test-only"}, {"api_key": "test-only"}])
def test_siliconcloud_configuration_and_runtime_key(tmp_path, value):
    config = tmp_path / ".baiwork" / "config.json"
    config.parent.mkdir()
    config.write_text(json.dumps({"siliconflow": value}))
    models = json.loads(node("""
        import {siliconcloudKey, modelsConfig} from './lib/siliconcloud.mjs';
        import assert from 'node:assert/strict';
        import {readFileSync} from 'node:fs';
        assert.equal(siliconcloudKey(process.argv[1], {}), 'test-only');
        assert.equal(siliconcloudKey(process.argv[1], {SILICONFLOW_API_KEY: 'override'}), 'override');
        const settings = JSON.parse(readFileSync('.pi/settings.json', 'utf8'));
        assert.throws(() => modelsConfig(settings, '!key', {base_url: 'https://example.org/v1'}));
        assert.throws(() => modelsConfig({...settings, defaultProvider: 'wrong-provider'}, '!key', {}),
          /requires the ming-siliconcloud provider/);
        assert.throws(() => modelsConfig({...settings, defaultModel: 'Qwen/*'}, '!key', {}),
          /requires an exact SiliconCloud model ID/);
        process.stdout.write(JSON.stringify(modelsConfig(settings, '!key', {})));
    """, tmp_path))
    assert models == {"providers": {"ming-siliconcloud": {
        "baseUrl": "https://api.siliconflow.cn/v1",
        "api": "openai-completions",
        "apiKey": "!key",
        "models": [{"id": "Qwen/Qwen3.5-4B", "name": "Qwen/Qwen3.5-4B", "input": ["text"]}],
    }}}


def test_project_settings_select_siliconcloud():
    settings = json.loads((ROOT / ".pi/settings.json").read_text())
    assert settings["defaultProvider"] == "ming-siliconcloud"
    assert settings["defaultModel"] == "Qwen/Qwen3.5-4B"


def test_search_web_tool_forwards_a_cancellable_request_and_surfaces_plain_errors():
    node("""
        import assert from 'node:assert/strict';
        import registerSearchWeb from './.pi/extensions/ming-search.ts';
        const tools = new Map();
        const calls = [];
        registerSearchWeb({registerTool: tool => tools.set(tool.name, tool)}, async (input, {signal}) => {
          calls.push({input, signal});
          return {answer: 'A fixture result.', topic: input.topic, depth: input.depth, results: []};
        });
        const tool = tools.get('search_web');
        assert.ok(tool);
        assert.deepEqual(tool.parameters.required, ['query', 'topic', 'depth']);
        assert.deepEqual(tool.parameters.properties.topic.enum, ['general', 'news', 'finance']);
        assert.equal(tool.parameters.properties.query.maxLength, 500);
        assert.deepEqual(tool.parameters.properties.depth.enum, ['ultra-fast', 'fast', 'basic', 'advanced']);
        const controller = new AbortController();
        const input = {query: 'latest AI news', topic: 'news', depth: 'advanced'};
        const result = await tool.execute('search-1', input, controller.signal);
        assert.deepEqual(calls, [{input, signal: controller.signal}]);
        assert.deepEqual(result.details, {answer: 'A fixture result.', topic: 'news', depth: 'advanced', results: []});
        assert.equal(result.content[0].text, JSON.stringify(result.details));

        const failingTools = new Map();
        registerSearchWeb({registerTool: tool => failingTools.set(tool.name, tool)}, async () => {
          throw new Error('请先登录 SCA 账户。');
        });
        await assert.rejects(failingTools.get('search_web').execute('search-2', input), /请先登录 SCA 账户/);
    """)


@pytest.mark.parametrize("option", ["--help", "--version"])
def test_informational_cli_needs_no_writable_state(tmp_path, option):
    unavailable = tmp_path / "unavailable"
    unavailable.write_text("no state can be created beneath this file")
    result = subprocess.run(
        [str(ROOT / "bin/pi"), option], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        universal_newlines=True, env={**os.environ, "MING_AGENT_STATE_DIR": str(unavailable / "state")}, timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip()


@pytest.mark.parametrize(("prompt", "reply"), [
    ("只回复 MING_OK", "MING_OK"),
    ("用 bash 执行 stat -f %m README.md，只返回这条命令的输出", "我无法执行命令。"),
])
def test_print_routes_exact_model_with_capability_policy(tmp_path, prompt, reply):
    preload = tmp_path / "mock-siliconcloud.mjs"
    preload.write_text("""
        import assert from 'node:assert/strict';
        import {existsSync} from 'node:fs';
        const mockFetch = async (input, init) => {
          const request = new Request(input, init);
          assert.ok([
            'https://api.siliconflow.cn/v1/chat/completions',
            'https://api.siliconflow.com/v1/chat/completions',
          ].includes(request.url), `Unexpected request URL ${request.url}`);
          assert.equal(request.headers.get('authorization'), 'Bearer fixture-key');
          const payload = await request.json();
          assert.equal(payload.model, 'Qwen/Qwen3.5-4B');
          const system = payload.messages.find(({role}) => role === 'system').content;
          for (const rule of ['没有 Shell、Bash', '我无法执行命令。', '仅在用户询问最新、近期事实、时事或新闻更新时调用', '禁止编造执行结果',
                              '无权限，未执行', '逐字引用实际返回的内容，不改写、不补全']) {
            assert.ok(system.includes(rule), rule);
          }
          const toolList = system.match(/已注册工具：([^。]+)。/)[1].split(', ');
          const tools = payload.tools.map(({function: tool}) => tool.name).sort();
          assert.deepEqual(toolList, tools);
          const office = existsSync('/usr/bin/python3') && existsSync('office/vendor/pptx/__init__.py')
            ? ['create_docx', 'create_pdf', 'create_pptx', 'create_xlsx'] : [];
          const papyrus = existsSync('/usr/bin/papyrus-workbench')
            ? ['papyrus_create', 'papyrus_export', 'papyrus_list', 'papyrus_propose', 'papyrus_read'] : [];
          assert.deepEqual(tools, ['create_app', ...office, 'delete_app', 'edit_app', 'get_task_status', 'list_apps', 'list_tasks',
                                  ...papyrus, 'preview_app', 'read', 'rerun_task', 'search_web']);
          const base = { id: 'fixture', object: 'chat.completion.chunk', model: 'Qwen/Qwen3.5-4B' };
          const chunk = (delta, finish_reason = null) =>
            `data: ${JSON.stringify({...base, choices: [{index: 0, delta, finish_reason}]})}\\n\\n`;
          return new Response(chunk({ role: 'assistant', content: process.env.MING_TEST_REPLY }) +
            chunk({}, 'stop') + 'data: [DONE]\\n\\n', {headers: {'content-type': 'text/event-stream'}});
        };
        Object.defineProperty(globalThis, 'fetch', { get: () => mockFetch, set() {} });
    """)
    env = {
        **os.environ,
        "MING_AGENT_STATE_DIR": str(tmp_path / "state"),
        "SILICONFLOW_API_KEY": "fixture-key",
        "MING_SILICONCLOUD_MODEL": "Qwen/Qwen3.5-4B",
        "NODE_OPTIONS": f'--import "{preload.as_uri()}"',
        "MING_TEST_REPLY": reply,
    }
    result = subprocess.run(
        [str(ROOT / "bin/pi"), "--print", prompt],
        cwd=ROOT, env=env, text=True, capture_output=True, timeout=20,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == reply
    assert "No models match pattern" not in result.stderr

    result = subprocess.run(
        [str(ROOT / "bin/pi"), "--check"],
        cwd=ROOT, env={**env, "MING_SILICONCLOUD_MODEL": "Qwen/*"},
        text=True, capture_output=True, timeout=20,
    )
    assert result.returncode != 0
    assert "requires an exact SiliconCloud model ID" in result.stderr


@pytest.mark.skipif(sys.platform != "darwin", reason="Baiwork Keychain is macOS-specific")
def test_siliconcloud_keychain_reference(tmp_path):
    config = tmp_path / ".baiwork" / "config.json"
    config.parent.mkdir()
    config.write_text(json.dumps({"siliconflow": {"key_ref": "siliconflow"}}))
    node("""
        import assert from 'node:assert/strict';
        import {siliconcloudKey} from './lib/siliconcloud.mjs';
        const home = process.argv[1];
        const lookup = (command, args) => {
            assert.equal(command, '/usr/bin/security');
            assert.deepEqual(args, ['find-generic-password', '-s', 'bai-work', '-a', 'siliconflow', '-w']);
            return 'fixture-key\\n';
        };
        assert.equal(siliconcloudKey(home, {}, lookup), 'fixture-key');
        assert.equal(siliconcloudKey(home, {}, () => { throw new Error('Keychain unavailable'); }), '');
    """, tmp_path)
