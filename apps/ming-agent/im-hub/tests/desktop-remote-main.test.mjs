import assert from 'node:assert/strict';
import test from 'node:test';
import { setTimeout as delay } from 'node:timers/promises';
import { RemoteMain } from '../../app-chat/remote-main.mjs';
import { RemoteMainState } from '../../app-chat/remote-main-view.mjs';
import { createWorkspace, ticket } from './workspace-fixture.mjs';

async function until(read, predicate, message) {
  const deadline = Date.now() + 8000;
  while (Date.now() < deadline) {
    const value = await read();
    if (predicate(value)) return value;
    await delay(20);
  }
  assert.fail(message);
}

test('Electron remote main exchanges history, selected model, runtime and stop through the real Worker', {timeout: 20_000}, async t => {
  const worker = await createWorkspace(t);
  const base = await worker.ready;
  const userToken = await ticket('desktop-remote');
  const relayToken = await ticket('desktop-remote', 'im:relay', 'official-fixture');
  const otherToken = await ticket('other-account');
  async function api(path, token = userToken, method = 'GET', body) {
    const response = await fetch(new URL(path, base), {
      method, headers: {Authorization: `Bearer ${token}`, 'content-type': 'application/json'},
      ...(body && {body: JSON.stringify(body)}),
    });
    assert.equal(response.ok, true, `${path} returned ${response.status}`);
    return response.json();
  }
  const sync = (events = [], acks = []) => api('/api/relay/sync', relayToken, 'POST', {
    hostId: 'official-fixture', sessions: [{id: 'main', title: '主对话'}], events, acks,
  });
  await sync([
    {sessionId: 'main', runId: 'history-run', seq: 1, kind: 'text', text: '之前的回复'},
    {sessionId: 'main', runId: 'history-run', seq: 2, kind: 'end', status: 'completed'},
  ]);
  await api('/api/hosts', userToken, 'PUT', {hostId: 'official-fixture'});
  const view = new RemoteMainState();
  const remote = new RemoteMain({
    getSession: async () => ({userId: 'desktop-remote', token: userToken, hubUrl: base.origin, expiresIn: 300}),
    expectUser: () => 'desktop-remote',
    emit: value => view.apply(value),
  });
  t.after(() => remote.close());
  view.apply(remote.open());
  await until(() => view, value => value.canSend(), 'Remote main did not connect to the Worker');
  assert.equal(view.rows()[0].text, '之前的回复');

  const message = remote.send('用所选模型处理', {modelId: 'qa/fixture-model'});
  const delivery = await until(sync, value => value.commands.some(item => item.id === message.clientMsgId),
    'Selected host did not receive the message');
  const command = delivery.commands.find(item => item.id === message.clientMsgId);
  assert.equal(command.sessionId, 'main');
  assert.equal(command.modelId, 'qa/fixture-model');
  assert.equal(command.hostId, 'official-fixture');
  await sync([
    {sessionId: 'main', runId: 'active-run', seq: 3, kind: 'user',
      clientMsgId: message.clientMsgId, text: '用所选模型处理'},
    {sessionId: 'main', runId: 'active-run', seq: 4, kind: 'text', text: '处理完成'},
  ], [{id: message.clientMsgId}]);
  await until(() => view.rows(), rows => rows.some(item => item.text === '处理完成'), 'Runtime response did not arrive');
  assert.equal(view.rows().filter(item => item.text === '用所选模型处理').length, 1);
  remote.stop('active-run');
  const stopped = await until(sync, value => value.commands.some(item => item.kind === 'stop'),
    'The originating host did not receive stop');
  assert.equal(stopped.commands.find(item => item.kind === 'stop').runId, 'active-run');
  await sync([{sessionId: 'main', runId: 'active-run', seq: 5, kind: 'end', status: 'stopped'}]);
  await until(() => view.activeRun(), value => value === null, 'The completed run remained active');
  assert.deepEqual((await api('/api/history?session=main', otherToken)).messages, []);
  remote.close();
});
