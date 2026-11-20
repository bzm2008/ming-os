from test_ming_agent_pi_config import node


def test_user_bash_denial_returns_no_command_output():
    node("""
        import assert from 'node:assert/strict';
        import permissions from './.pi/extensions/ming-permissions.ts';
        const handlers = new Map();
        const tools = [];
        permissions({ on: (event, handler) => handlers.set(event, handler),
                      registerTool: ({name}) => tools.push(name) }, {});
        assert.deepEqual(tools, ['read']);
        for (const excludeFromContext of [false, true]) {
          assert.deepEqual(await handlers.get('user_bash')({command: 'echo hi', excludeFromContext}), {
            result: { output: '我无法执行命令。', exitCode: 126, cancelled: false, truncated: false },
          });
        }
    """)


def test_sentinel_wire_arguments_and_fail_closed():
    node("""
        import assert from 'node:assert/strict';
        import { requestPermission, permissionGate } from './lib/permissions.mjs';
        const input = {command: 'printf test'};
        const fakeBus = async (file, args, options) => {
          assert.equal(file, '/usr/bin/busctl');
          assert.deepEqual(args.slice(3), ['call', 'os.ming.Sentinel1', '/os/ming/Sentinel1',
            'os.ming.Sentinel1', 'RequestPermission', 'sa{sv}', 'bash', '2', 'args', 's',
            JSON.stringify(input), 'cwd', 's', '/tmp']);
          assert.equal(options.timeout, 122000);
          return {stdout: '{"type":"ba{sv}","data":[true,{}]}'};
        };
        assert.equal(await requestPermission('bash', input, '/tmp', undefined, fakeBus), true);
        for (const stdout of ['bad JSON', '{"type":"ba{sv}","data":[true,{"args":1}]}',
          '{"type":"ba{sv}","data":[false,{}]}', '{"type":"ba{sv}","data":[true,[]]}']) {
          assert.equal(await requestPermission('bash', input, '/tmp', undefined, async () => ({stdout})), false);
        }
        assert.equal(await requestPermission('bash', input, '/tmp', undefined, async () => {throw Error()}), false);
        const requests = [];
        const gate = permissionGate(async (operation) => { requests.push(operation); return operation === 'bash'; });
        const event = {toolCallId: 'id', toolName: 'bash', input};
        assert.equal(await gate.before({...event, toolName: 'read'}, {cwd: '/tmp'}), undefined);
        assert.deepEqual(requests, []);
        assert.equal((await gate.before({...event, toolName: 'write_file'}, {cwd: '/tmp'})).block, true);
        assert.throws(() => gate.require('no-hook', 'bash', input));
        assert.equal(await gate.before(event, {cwd: '/tmp'}), undefined);
        gate.require('id', 'bash', input);
        assert.throws(() => gate.require('id', 'bash', input));
        await gate.before(event, {cwd: '/tmp'});
        assert.throws(() => gate.require('id', 'bash', {command: 'changed'}));
    """)
