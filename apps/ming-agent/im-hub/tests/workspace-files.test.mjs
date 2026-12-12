import test from 'node:test';
import assert from 'node:assert/strict';
import { createWorkspace, ticket } from './workspace-fixture.mjs';
import { conversationRows } from '../public/conversation-state.mjs';

test('attachments bind to an account, session, and host and remain readable in history and the resource library', async t => {
  const mf = await createWorkspace(t);
  const user = await ticket('files-user');
  const other = await ticket('files-other');
  const relay = await ticket('files-user', 'im:relay');
  const hostId = 'desktop-files';
  const hostKey = 'a'.repeat(64);
  const runId = crypto.randomUUID();
  const userFile = crypto.randomUUID();
  const result = crypto.randomUUID();
  const request = (token, path, init = {}) => mf.dispatchFetch('https://hub.test' + path, {
    ...init, headers: {...init.headers, ...(token && {Authorization: `Bearer ${token}`})},
  });
  const sync = (payload = {}, key = hostKey) => request(relay, '/api/relay/sync', {method: 'POST',
    body: JSON.stringify({hostId, hostKey: key, sessions: [], events: [], acks: [], ...payload})});
  const path = (id, sessionId = 'main', host = hostId) => `/api/files/${id}?session_id=${sessionId}&host_id=${host}`;
  const upload = (token, target, name, data, key, declared = data.length) => request(token, target, {
    method: 'POST', body: data,
    headers: {'X-Ming-Filename': encodeURIComponent(name), 'X-Ming-File-Size': String(declared),
      'Content-Type': 'text/html', ...(key && {'X-Ming-Host-Key': key})},
  });

  assert.equal((await sync()).status, 200);
  assert.equal((await sync({}, 'b'.repeat(64))).status, 403);
  assert.equal((await upload(user, path(userFile), '预算.pdf', 'pdf', undefined, 50 * 1024 * 1024 + 1)).status, 413);
  const uploaded = await upload(user, path(userFile), '预算.pdf', 'pdf');
  assert.equal(uploaded.status, 201);
  const attachment = await uploaded.json();
  assert.deepEqual(attachment, {id: userFile, hostId, name: '预算.pdf', mimeType: 'application/pdf', size: 3});
  assert.equal((await upload(user, path(userFile), '预算.pdf', 'BAD')).status, 200);
  assert.equal((await upload(user, path(userFile), '其他.pdf', 'pdf')).status, 409);
  assert.equal((await request(undefined, path(userFile))).status, 401);
  assert.equal((await request(other, path(userFile))).status, 404);
  assert.equal((await request(user, path(userFile, 'other-session'))).status, 404);
  assert.equal((await request(user, path(userFile, 'main', 'other-host'))).status, 404);
  assert.equal((await request(relay, path(userFile))).status, 403);
  const relayRead = () => request(relay, path(userFile), {headers: {'X-Ming-Host-Key': hostKey}});
  assert.equal((await relayRead()).status, 404, 'relay cannot see an unsent draft');
  const full = await request(user, path(userFile));
  assert.equal(full.headers.get('Content-Type'), 'application/pdf');
  assert.match(full.headers.get('Content-Disposition'), /^attachment;/u);
  assert.equal(await full.text(), 'pdf', 'a retry never overwrites previous bytes');
  const partial = await request(user, path(userFile), {headers: {Range: 'bytes=1-'}});
  assert.equal(partial.status, 206);
  assert.equal(partial.headers.get('Content-Range'), 'bytes 1-2/3');
  assert.equal(await partial.text(), 'df');
  assert.equal((await request(user, path(userFile), {headers: {Range: 'bytes=8-9'}})).status, 416);

  const ws = await mf.dispatchFetch(`https://hub.test/ws?session=main&token=${user}`, {headers: {Upgrade: 'websocket'}});
  const socket = ws.webSocket;
  socket.accept();
  t.after(() => socket.close());
  const waitFor = type => new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      socket.removeEventListener('message', onMessage);
      reject(new Error(`Missing ${type} event`));
    }, 5000);
    function onMessage(event) {
      const value = JSON.parse(event.data);
      if (value.type !== type) return;
      clearTimeout(timer);
      socket.removeEventListener('message', onMessage);
      resolve(value);
    }
    socket.addEventListener('message', onMessage);
  });
  const welcome = waitFor('welcome');
  socket.send(JSON.stringify({type: 'hello', token: user}));
  await welcome;
  // A later switch must leave the upload and the message with their original host.
  const secondHost = 'replacement-desktop';
  assert.equal((await sync({hostId: secondHost}, '2'.repeat(64))).status, 200);
  const switchHost = await request(user, '/api/hosts', {
    method: 'PUT', body: JSON.stringify({hostId: secondHost}),
  });
  assert.equal((await switchHost.json()).defaultHostId, secondHost);
  const msg = waitFor('msg');
  socket.send(JSON.stringify({type: 'msg', kind: 'text', body: '检查附件', client_msg_id: 'upload-message',
    attachments: [userFile]}));
  assert.deepEqual((await msg).body.attachments, [attachment]);
  assert.equal(await (await relayRead()).text(), 'pdf');
  const {commands} = await (await sync()).json();
  assert.deepEqual(commands[0].attachments, [attachment]);
  assert.equal(commands[0].hostId, hostId);
  assert.deepEqual((await (await sync({hostId: secondHost}, '2'.repeat(64))).json()).commands, []);

  const event = {kind: 'file', runId, sessionId: 'main', seq: 1, attachment: {id: result, name: 'forged'}};
  assert.equal((await sync({events: [event]})).status, 400);
  assert.equal((await upload(relay, path(result), '答复.pdf', 'doc', hostKey)).status, 201);
  const runtime = waitFor('runtime');
  assert.equal((await sync({events: [event]})).status, 200);
  assert.equal((await runtime).event.attachment.name, '答复.pdf');
  const history = await (await request(user, '/api/history?session=main')).json();
  const rows = conversationRows(history.messages);
  assert.deepEqual(rows.map(row => row.attachments[0].id), [userFile, result]);
  const workspace = await (await request(user, '/api/workspace')).json();
  assert.deepEqual(new Set(workspace.resources.map(item => item.id)), new Set([userFile, result]));
  const otherWorkspace = await (await request(other, '/api/workspace')).json();
  assert.deepEqual(otherWorkspace.resources, []);
});
