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
        const [original] = (await tools.get('list_tasks').execute('', {})).details;
        const {job_id} = original;
        assert.equal(original.trigger_source, 'manual');
        assert.equal(original.trigger_reason, null);
        start('rerun it');
        await tools.get('rerun_task').execute('', {job_id});
        settle();
        assert.deepEqual(sent, ['first task']);
        start('first task');
        call('tool_call', event);
        call('tool_result', {...event, content: [{type: 'text', text: 'done'}], isError: false});
        settle([{role: 'assistant', stopReason: 'error'}]);
        const {details} = await tools.get('get_task_status').execute('', {job_id});
        assert.equal(details.status, 'failed');
        assert.deepEqual(details.runs.map(({source}) => source), ['rerun', 'pi']);
        const [rerun, first] = details.runs;
        for (const [entry, source, reason] of [
          [first, 'manual', null], [rerun, 'resume', `Rerun requested for job_id ${job_id}`],
        ]) {
          for (const row of [entry, ...entry.activities]) {
            assert.equal(row.trigger_source, source);
            assert.equal(row.trigger_reason, reason);
          }
          assert.equal(entry.activities.length, 1);
        }
        const [latest] = (await tools.get('list_tasks').execute('', {filter: 'failed'})).details;
        assert.equal(latest.job_id, job_id);
        assert.equal(latest.trigger_source, 'resume');
        assert.equal(latest.trigger_reason, rerun.trigger_reason);
        call('session_shutdown', {});
    """, tmp_path)
    with sqlite3.connect(database) as connection:
        activities = connection.execute("SELECT tool, args, result FROM activities").fetchall()
    assert len(activities) == 2
    for tool, args, result in activities:
        assert tool == "read"
        assert "hide-me" not in args
        assert "done" in result


def test_activity_trigger_migration_is_idempotent(tmp_path):
    database = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(database) as connection:
        connection.executescript("""
            CREATE TABLE tasks (job_id TEXT PRIMARY KEY, title TEXT, prompt TEXT,
                status TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE runs (run_id TEXT PRIMARY KEY, job_id TEXT REFERENCES tasks(job_id),
                started_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, finished_at TIMESTAMP,
                owner_pid INTEGER, status TEXT, source TEXT);
            CREATE TABLE activities (activity_id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT REFERENCES runs(run_id), tool TEXT, args TEXT, result TEXT,
                executed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
            INSERT INTO tasks(job_id, title, prompt, status) VALUES ('legacy', 'Previous', 'Previous prompt', 'completed');
            INSERT INTO runs(run_id, job_id, owner_pid, status, source) VALUES ('older-run', 'legacy', 1, 'completed', 'pi');
            INSERT INTO activities(run_id, tool, args, result) VALUES ('older-run', 'read', '{}', '{}');
        """)
    node("""
        import assert from 'node:assert/strict';
        import { TaskStore } from './lib/tasks.mjs';
        const path = process.argv[1];
        let store = new TaskStore(path);
        const runs = [];
        for (const [source, reason] of [['schedule', 'Daily reminder'], ['event', 'File changed']]) {
          const {jobId, runId} = store.begin('New prompt', source, null, reason);
          const activityId = store.record(runId, 'read', {});
          store.result(activityId, {ok: true});
          store.finish(runId);
          runs.push({jobId, source, reason});
        }
        store.close();
        store = new TaskStore(path);
        const legacy = store.status('legacy').runs[0].activities[0];
        assert.equal(legacy.trigger_source, 'manual');
        assert.equal(legacy.trigger_reason, null);
        for (const {jobId, source, reason} of runs) {
          const [activity] = store.status(jobId).runs[0].activities;
          assert.equal(activity.trigger_source, source);
          assert.equal(activity.trigger_reason, reason);
        }
        store.close();
    """, database)
    with sqlite3.connect(database) as connection:
        for table in ("runs", "activities"):
            columns = [column[1] for column in connection.execute(f"PRAGMA table_info({table})")]
            assert columns.count("trigger_source") == columns.count("trigger_reason") == 1
