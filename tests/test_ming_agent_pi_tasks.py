import sqlite3

from test_ming_agent_pi_config import node


def test_task_store_and_extension_lifecycle(tmp_path):
    database = tmp_path / "tasks.sqlite3"
    node("""
        import assert from 'node:assert/strict';
        import tasks from './.pi/extensions/ming-tasks.ts';
        process.env.MING_AGENT_STATE_DIR = process.argv[1];
        const handlers = new Map(), tools = new Map(), sent = [];
        tasks({on: (name, callback) => handlers.set(name, callback),
          registerTool: (tool) => tools.set(tool.name, tool), sendUserMessage: (prompt) => sent.push(prompt)});
        const call = (name, event) => handlers.get(name)(event, {});
        const start = (prompt) => { call('before_agent_start', {messageType: 'user', prompt}); call('agent_start', {}); };
        const settle = (messages = []) => { call('agent_end', {messages}); call('agent_settled', {}); };
        start('first task');
        const event = {toolCallId: 'test', toolName: 'read', input: {path: 'sample', api_key: 'hide-me'}};
        call('tool_call', event);
        call('tool_result', {...event, content: [{type: 'text', text: 'done'}], isError: false});
        settle();
        const [{job_id}] = (await tools.get('list_tasks').execute('', {})).details;
        start('rerun it');
        await tools.get('rerun_task').execute('', {job_id});
        settle();
        assert.deepEqual(sent, ['first task']);
        start('first task');
        settle([{role: 'assistant', stopReason: 'error'}]);
        const {details} = await tools.get('get_task_status').execute('', {job_id});
        assert.equal(details.status, 'failed');
        assert.deepEqual(details.runs.map(({source}) => source), ['rerun', 'pi']);
        call('session_shutdown', {});
    """, tmp_path)
    with sqlite3.connect(database) as connection:
        tool, args, result = connection.execute("SELECT tool, args, result FROM activities").fetchone()
    assert tool == "read"
    assert "hide-me" not in args
    assert "done" in result
