import assert from 'node:assert/strict';
import { chmodSync, mkdirSync, mkdtempSync, rmSync } from 'node:fs';
import { once } from 'node:events';
import { createServer } from 'node:http';
import { spawn } from 'node:child_process';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import test from 'node:test';
import { createConnectorRuntime } from '../apps/ming-agent/lib/connector-runtime.mjs';
import { startFeishuListener } from '../apps/ming-agent/lib/connector-feishu-transport.mjs';
import { createBrokerConnection } from '../apps/ming-agent/lib/sca-account.mjs';

const appId = 'cli_fixture';
const tenantKey = 'tenant-fixture';
const configuration = {label: 'Local fixture', credentialRef: 'fixture', appId, tenantKey, botOpenId: 'ou_bot',
  enabled: true, directAllowlist: ['ou_a', 'ou_b'], groupAllowlist: ['oc_group']};
function event(sequence, senderId = 'ou_a', chatType = 'p2p') {
  return JSON.stringify({schema: '2.0', header: {event_id: `evt_${sequence}`, event_type: 'im.message.receive_v1',
    token: 'fixture-token', app_id: appId, tenant_key: tenantKey}, event: {
    sender: {sender_id: {open_id: senderId}, sender_type: 'user', tenant_key: tenantKey},
    message: {message_id: `om_${sequence}`, chat_type: chatType, chat_id: chatType === 'group' ? 'oc_group' : 'oc_chat', message_type: 'text',
      mentions: chatType === 'group' ? [{id: {open_id: 'ou_bot'}, key: '@_user_1'}] : [],
      content: JSON.stringify({text: `private request ${sequence}`})},
  }});
}

test('isolates IM model context and settles durable confirmations without implicit retries', async () => {
  const directory = mkdtempSync(join(tmpdir(), 'ming-im-test-'));
  const prompts = [];
  const replies = [];
  const options = {path: join(directory, 'connectors.sqlite3'),
    resolveSecret: async () => ({appId, tenantKey, appSecret: 'fixture', verificationToken: 'fixture-token'}),
    generateImReply: async ({messages}) => { prompts.push(messages); return `Local answer ${prompts.length}`; },
    sendImReply: async ({source, text, uuid, checkCurrent}) => {
      checkCurrent();
      replies.push({source, text, uuid});
      if (source.messageId === 'om_2') throw Object.assign(new Error('fixture closed connection'), {code: 'delivery_unknown'});
      return {status: 'sent', messageId: 'om_reply_fixture'};
    },
  };
  let runtime = createConnectorRuntime(options);
  try {
    const bot = await runtime.dispatch('im.bot.save', configuration);
    const first = await runtime.receiveFeishu(bot.id, event(1));
    assert.equal(await runtime.drainIm(), 0);
    await runtime.dispatch('im.reply.preview', {botId: bot.id, id: first.id});
    assert.equal(await runtime.drainIm(), 1);
    const [initial] = await runtime.dispatch('im.reply.list', {botId: bot.id});
    assert.equal(initial.status, 'draft');
    assert.equal(replies.length, 0);
    await assert.rejects(runtime.dispatch('im.reply.confirm', {botId: bot.id, id: initial.id, confirmed: false}));
    await runtime.dispatch('im.reply.confirm', {botId: bot.id, id: initial.id, confirmed: true});
    assert.equal(replies.length, 0);
    assert.equal(await runtime.drainIm(), 1);
    assert.equal(replies[0].source.messageId, 'om_1');

    await runtime.dispatch('im.bot.save', {...configuration, id: bot.id, replyMode: 'draft'});
    for (const [sequence, sender] of [[2, 'ou_a'], [3, 'ou_b']]) await runtime.receiveFeishu(bot.id, event(sequence, sender));
    assert.deepEqual(await runtime.receiveFeishu(bot.id, event(2)), {status: 'duplicate'});
    assert.equal(await runtime.drainIm(), 2);
    assert.ok(JSON.stringify(prompts[1]).includes('Local answer 1'));
    assert.ok(!JSON.stringify(prompts[2]).includes('private request 1'));
    const second = (await runtime.dispatch('im.reply.list', {botId: bot.id})).find(({messageId}) => messageId === 'om_2');
    await runtime.dispatch('im.reply.confirm', {botId: bot.id, id: second.id, confirmed: true});
    await runtime.drainIm();
    await runtime.close();
    runtime = createConnectorRuntime(options);
    assert.equal(await runtime.drainIm(), 0);
    assert.equal((await runtime.dispatch('im.reply.list', {botId: bot.id})).find(({id}) => id === second.id).status, 'delivery_unknown');
    await assert.rejects(runtime.dispatch('im.reply.confirm', {botId: bot.id, id: second.id, confirmed: true}));
    assert.equal(replies.length, 2);
    assert.equal(prompts.length, 3);
  } finally { await runtime.close(); rmSync(directory, {recursive: true, force: true}); }
});

test('automatic replies require explicit authorization of private senders and never send to a group automatically', async () => {
  const directory = mkdtempSync(join(tmpdir(), 'ming-im-bot-'));
  const outgoing = [];
  const runtime = createConnectorRuntime({path: join(directory, 'connectors.sqlite3'),
    resolveSecret: async () => ({verificationToken: 'fixture-token'}), generateImReply: async () => 'Local automated answer',
    sendImReply: async ({source}) => { outgoing.push(source); return {status:'sent', messageId:'om_local'}; },
  });
  try {
    const auto = {...configuration, replyMode: 'auto'};
    await assert.rejects(runtime.dispatch('im.bot.save', auto), {code: 'invalid_input'});
    const allowed = await runtime.dispatch('im.bot.save', {...auto, confirmAuto: true});
    await assert.rejects(runtime.dispatch('im.bot.save', {...auto, id: allowed.id, directAllowlist: ['ou_a', 'ou_c']}), {code: 'invalid_input'});
    await runtime.receiveFeishu(allowed.id, event(4));
    await runtime.receiveFeishu(allowed.id, event(5, 'ou_a', 'group'));
    assert.equal(await runtime.drainIm(), 3);
    assert.deepEqual(outgoing.map(({messageId, conversationKey}) => [messageId, conversationKey]), [['om_4', 'c2c:ou_a']]);
    assert.equal((await runtime.dispatch('im.reply.list', {botId: allowed.id})).find(row => row.messageId === 'om_5').status, 'draft');
  } finally { await runtime.close(); rmSync(directory, {recursive: true, force: true}); }
});

test('loopback callbacks create three model turns while only confirmed messages reach Feishu', {timeout: 15_000}, async () => {
  const directory = mkdtempSync('/tmp/ming-im-route-');
  const modelRequests = [];
  const outbound = [];
  const modelServer = createServer(async (request, response) => {
    try {
      assert.equal(request.url, '/v1/chat/completions');
      assert.equal(request.headers.authorization, undefined);
      const parts = [];
      for await (const part of request) parts.push(part);
      const model = JSON.parse(Buffer.concat(parts));
      modelRequests.push(model);
      response.setHeader('Content-Type', 'application/json');
      response.end(JSON.stringify({choices: [{finish_reason: 'stop', message: {
        role: 'assistant', content: `Draft ${modelRequests.length}`,
      }}]}));
    } catch { response.destroy(); }
  });
  const options = {path: join(directory, 'connectors.sqlite3'),
    connectSca: createBrokerConnection({runtimeDir: directory}),
    resolveSecret: async () => ({appId, tenantKey, appSecret: 'fixture-secret', verificationToken: 'fixture-token'}),
    fetch: async (url, request) => {
      assert.equal(new URL(url).origin, 'https://open.feishu.cn');
      assert.equal(request.method, 'POST');
      if (url.endsWith('/internal')) {
        outbound.push({kind: 'token'});
        return Response.json({code: 0, tenant_access_token: 'fixture-tenant-token', expire: 3600});
      }
      const messageId = new URL(url).pathname.split('/').at(-2);
      outbound.push({kind: 'reply', messageId, payload: JSON.parse(request.body)});
      if (messageId === 'om_2') throw new TypeError('fixture transport dropped after write');
      return Response.json({code: 0, data: {message_id: 'om_reply_1', parent_id: messageId}});
    },
  };
  let runtime;
  let callback;
  try {
    mkdirSync(join(directory, 'ming-ai'), {mode: 0o700});
    const socket = join(directory, 'ming-ai', 'sca.sock');
    modelServer.listen(socket);
    await once(modelServer, 'listening');
    chmodSync(socket, 0o600);
    runtime = createConnectorRuntime(options);
    const {id: botId} = await runtime.dispatch('im.bot.save', {...configuration, replyMode: 'draft'});
    callback = await startFeishuListener({runtime, port: 0});
    const endpoint = `http://127.0.0.1:${callback.address().port}/feishu/${botId}`;
    const deliver = async body => {
      const result = await fetch(endpoint, {method: 'POST', headers: {'Content-Type': 'application/json'}, body});
      await result.arrayBuffer();
      assert.equal(result.status, 200);
    };
    const find = async expected => (await runtime.dispatch('im.reply.list', {botId})).find(row => row.messageId === expected);
    await deliver(event(1));
    await deliver(event(1));
    assert.equal(await runtime.drainIm(), 1);
    const first = await find('om_1');
    assert.equal(first.status, 'draft');
    assert.equal(outbound.length, 0);
    await runtime.dispatch('im.reply.confirm', {botId, id: first.id, confirmed: true});
    assert.equal(await runtime.drainIm(), 1);
    assert.equal((await find('om_1')).status, 'sent');
    await deliver(event(2));
    await deliver(event(3, 'ou_b'));
    assert.equal(await runtime.drainIm(), 2);
    const second = await find('om_2');
    await runtime.dispatch('im.reply.confirm', {botId, id: second.id, confirmed: true});
    assert.equal(await runtime.drainIm(), 1);
    await runtime.close();
    runtime = createConnectorRuntime(options);
    assert.equal(await runtime.drainIm(), 0);
    await assert.rejects(runtime.dispatch('im.reply.confirm', {botId, id: second.id, confirmed: true}));
    assert.equal((await find('om_2')).status, 'delivery_unknown');
    assert.equal((await find('om_3')).status, 'draft');
    assert.deepEqual(outbound.filter(row => row.kind === 'reply').map(row => [row.messageId, row.payload.uuid]),
      [['om_1', first.id], ['om_2', second.id]]);
    assert.equal(outbound.filter(row => row.kind === 'token').length, 2);
    assert.equal(modelRequests.length, 3);
    for (const request of modelRequests) assert.ok(!('tools' in request));
    assert.deepEqual(modelRequests[1].messages.filter(row => row.role !== 'system').map(row => row.content),
      ['private request 1', 'Draft 1', 'private request 2']);
    assert.deepEqual(modelRequests[2].messages.filter(row => row.role !== 'system').map(row => row.content), ['private request 3']);
    assert.deepEqual(await runtime.dispatch('im.health', {botId}), {
      status: 'ok', replies: {draft: 1, sent: 1, delivery_unknown: 1},
    });
  } finally {
    await runtime?.close();
    for (const server of [callback, modelServer]) {
      server?.closeAllConnections();
      if (server?.listening) await new Promise(resolve => server.close(resolve));
    }
    rmSync(directory, {recursive: true, force: true});
  }
});

test('CLI serve-feishu publishes its local listener and health exposes counts only', {timeout: 10_000}, async () => {
  const state = mkdtempSync('/tmp/ming-im-cli-');
  const cli = new URL('../apps/ming-agent/bin/connector.mjs', import.meta.url);
  const environment = {...process.env, MING_AGENT_STATE_DIR: state};
  const run = (args) => spawn(process.execPath, [cli.pathname, ...args], {env: environment, stdio: ['ignore', 'pipe', 'pipe']});
  const listener = run(['serve-feishu', '0']);
  const listenerClosed = once(listener, 'close');
  try {
    const [data] = await once(listener.stdout, 'data');
    const {status, address} = JSON.parse(data);
    assert.equal(status, 'listening');
    assert.equal(address.address, '127.0.0.1');
    const response = await fetch(`http://${address.address}:${address.port}/feishu/absent`, {
      method: 'POST', headers: {'content-type': 'application/json'}, body: '{}',
    });
    assert.equal(response.status, 404);
    assert.deepEqual(await response.json(), {});
    const health = run(['health']);
    const healthClosed = once(health, 'close');
    const [body] = await once(health.stdout, 'data');
    assert.deepEqual(JSON.parse(body), {status: 'ok', replies: {}});
    assert.equal((await healthClosed)[0], 0);
  } finally {
    listener.kill('SIGTERM');
    assert.equal((await listenerClosed)[0], 0);
    rmSync(state, {recursive: true, force: true});
  }
});
