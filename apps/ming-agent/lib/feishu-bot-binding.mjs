import {createHash, randomUUID} from 'node:crypto';
import {connectorError} from './connector-feishu.mjs';
import {createFeishuBotTransport, feishuBotCredentials} from './feishu-bot-transport.mjs';

const secretKind = 'feishu-bot';
const idPattern = /^[A-Za-z0-9_-]{1,160}$/u;
const replyLimit = 11_500;
const reference = id => 'fs_' + id;
const digest = value => createHash('sha256').update(value).digest('hex');

export function initializeFeishuBotBindings(db) {
  db.exec(`CREATE TABLE IF NOT EXISTS feishu_bot_bindings (
    id TEXT PRIMARY KEY, owner TEXT NOT NULL, status TEXT NOT NULL, app_id TEXT,
    open_id TEXT, domain TEXT, session TEXT NOT NULL UNIQUE, message TEXT,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
  );
  CREATE UNIQUE INDEX IF NOT EXISTS feishu_bot_active_app ON feishu_bot_bindings(app_id) WHERE status='connected';
  CREATE TABLE IF NOT EXISTS feishu_bot_deliveries (
    binding TEXT NOT NULL REFERENCES feishu_bot_bindings(id), id TEXT NOT NULL, sender TEXT NOT NULL,
    text TEXT, status TEXT NOT NULL, run TEXT, PRIMARY KEY(binding,id)
  );
  CREATE INDEX IF NOT EXISTS feishu_bot_delivery_state ON feishu_bot_deliveries(binding,status);`);
}

export function createFeishuBotBinding({db, api = createFeishuBotTransport(), now = Date.now,
  controller, owner, registerSession, resolveSecret, storeSecret, clearSecret}) {
  const lifetime = new AbortController();
  const flows = new Map();
  const sockets = new Map();
  const jobs = new Set();
  const requests = new Map();
  const starts = new Map();
  let previousOwner;
  let draining;
  const time = () => new Date(now()).toISOString();
  const statement = sql => db.prepare(sql);
  const findRow = (user, id) => statement('SELECT * FROM feishu_bot_bindings WHERE owner=? AND id=?').get(user, id);
  const activeFor = user => statement("SELECT * FROM feishu_bot_bindings WHERE owner=? AND status='connected'").all(user);
  const isActive = (user, id) => owner() === user && !lifetime.signal.aborted && findRow(user, id)?.status === 'connected';

  function track(operation) {
    const job = Promise.resolve().then(operation);
    jobs.add(job);
    void job.finally(() => jobs.delete(job)).catch(() => {});
    return job;
  }

  function view(row, includeFlow = true) {
    if (!row) return undefined;
    const flow = includeFlow ? flows.get(row.id) : undefined;
    return {
      id: row.id, platform: 'feishu', status: row.status,
      ...(flow?.qrUrl && row.status === 'pending' ? {qrUrl: flow.qrUrl} : {}),
      ...(flow?.expiresAt && row.status === 'pending' ? {expiresAt: new Date(flow.expiresAt).toISOString()} : {}),
      ...(row.open_id ? {providerRef: row.open_id} : {}),
      ...(row.message ? {message: row.message} : {}),
      createdAt: row.created_at, updatedAt: row.updated_at,
    };
  }

  function update(row, status, message = null) {
    statement('UPDATE feishu_bot_bindings SET status=?,message=?,updated_at=? WHERE id=?')
      .run(status, message, time(), row.id);
    return view(findRow(row.owner, row.id));
  }

  function expire(row) {
    const flow = flows.get(row.id);
    if (row.status === 'pending' && (!flow || flow.expiresAt <= now())) {
      flow?.abort.abort();
      flows.delete(row.id);
      return update(row, 'expired', '飞书扫码授权已过期，请重新扫码。');
    }
    return view(row);
  }

  function current(user) { return owner() === user && !lifetime.signal.aborted; }

  async function start(user) {
    if (!current(user)) throw connectorError('authorization_required', '请先登录 SCA 账户。');
    if (!idPattern.test(user ?? '')) throw connectorError('invalid_input', 'SCA 账户标识无效。');
    if (starts.has(user)) return starts.get(user);
    const operation = track(async () => {
      const existing = statement(`SELECT * FROM feishu_bot_bindings WHERE owner=?
        AND status IN ('pending','connected') ORDER BY rowid DESC LIMIT 1`).get(user);
      if (existing) {
        const result = expire(existing);
        if (['pending', 'connected'].includes(result.status)) return result;
      }
      let started;
      try { started = await api.start(lifetime.signal); }
      catch { throw connectorError('upstream_error', '无法创建飞书扫码授权，请稍后重试。'); }
      if (!current(user)) throw connectorError('authorization_required', 'SCA 账户已切换，请重新扫码。');
      const id = randomUUID();
      const timestamp = time();
      statement('INSERT INTO feishu_bot_bindings(id,owner,status,session,created_at,updated_at) VALUES(?,?,?,?,?,?)')
        .run(id, user, 'pending', randomUUID(), timestamp, timestamp);
      flows.set(id, {data: started, domain: started.domain ?? 'feishu', qrUrl: started.qrUrl,
        expiresAt: now() + started.expiresIn, abort: new AbortController()});
      return view(findRow(user, id));
    }).finally(() => starts.delete(user));
    starts.set(user, operation);
    return operation;
  }

  async function status(user, id) {
    const row = findRow(user, id);
    if (!row) throw connectorError('not_found', '找不到飞书绑定。');
    if (!current(user)) throw connectorError('authorization_required', '请先登录对应的 SCA 账户。');
    const currentView = expire(row);
    if (currentView.status !== 'pending') return view(findRow(user, id));
    const flow = flows.get(id);
    if (!flow || flow.polling) return currentView;
    flow.polling = true;
    return track(async () => {
      try {
        const result = await api.status(flow.data, flow.abort.signal);
        if (flows.get(id) !== flow || !current(user)) return view(findRow(user, id));
        if (flow.expiresAt <= now() || result.status === 'expired') return expire({...row, status: 'pending'});
        if (result.status === 'denied') return update(row, 'denied', result.message ?? '已拒绝飞书授权。');
        if (result.status !== 'connected') return view(row);
        const secret = feishuBotCredentials(result.credentials);
        const key = reference(id);
        try { await storeSecret(secretKind, key, JSON.stringify(secret)); }
        catch { return update(row, 'failed', '无法存储飞书凭据，请确认系统密钥环可用后重试。'); }
        if (!current(user) || flows.get(id) !== flow) {
          await clearSecret(secretKind, key).catch(() => {});
          return view(findRow(user, id));
        }
        statement('UPDATE feishu_bot_bindings SET app_id=?,open_id=?,domain=?,status=?,message=?,updated_at=? WHERE id=?')
          .run(secret.appId, secret.openId, secret.domain, 'connected', null, time(), id);
        flows.delete(id);
        await open(findRow(user, id), secret);
        return view(findRow(user, id));
      } catch {
        if (flow.abort.signal.aborted || flows.get(id) !== flow) return view(findRow(user, id));
        return view(findRow(user, id));
      } finally { flow.polling = false; }
    });
  }

  function accept(row, value) {
    if (!isActive(row.owner, row.id) || !value || value.sender !== row.open_id ||
        typeof value.id !== 'string' || !/^om_[A-Za-z0-9_-]{1,197}$/u.test(value.id) || typeof value.text !== 'string' ||
        !value.text.trim() || Buffer.byteLength(value.text) > 8000) return;
    statement("INSERT OR IGNORE INTO feishu_bot_deliveries(binding,id,sender,text,status) VALUES(?,?,?,?,'queued')")
      .run(row.id, value.id, value.sender, value.text.trim());
  }

  async function open(row, secret) {
    if (!current(row.owner) || findRow(row.owner, row.id)?.status !== 'connected' || sockets.has(row.id)) return;
    let socket;
    try {
      socket = await api.connect(secret, {onMessage: value => accept(row, value), onClose: reason => {
        if (sockets.get(row.id) !== socket) return;
        sockets.delete(row.id);
        if (isActive(row.owner, row.id) && reason === 'replaced') {
          update(findRow(row.owner, row.id), 'failed', '飞书连接已在其他位置替换，请重新绑定。');
        }
      }});
      if (!current(row.owner) || findRow(row.owner, row.id)?.status !== 'connected') {
        socket.close();
        return;
      }
      sockets.set(row.id, socket);
      await socket.start?.();
      await socket.waitUntilReady?.();
      if (sockets.get(row.id) !== socket) socket.close();
    } catch {
      if (socket && sockets.get(row.id) === socket) {
        sockets.delete(row.id);
        socket.close();
      }
      if (current(row.owner) && findRow(row.owner, row.id)?.status === 'connected') {
        update(findRow(row.owner, row.id), 'connected', '飞书长连接暂不可用，正在尝试恢复。');
      }
    }
  }

  async function finish(user, id, state = 'disconnected') {
    if (!['cancelled', 'disconnected'].includes(state)) throw connectorError('invalid_input', '飞书绑定状态无效。');
    const row = findRow(user, id);
    if (!row) throw connectorError('not_found', '找不到飞书绑定。');
    if (owner() !== user) throw connectorError('authorization_required', '请先登录对应的 SCA 账户。');
    flows.get(id)?.abort.abort();
    flows.delete(id);
    sockets.get(id)?.close();
    sockets.delete(id);
    requests.get(id)?.abort();
    statement("UPDATE feishu_bot_deliveries SET status=?,text=NULL WHERE binding=? AND status IN ('queued','running')")
      .run(state, id);
    for (const {run} of statement("SELECT run FROM feishu_bot_deliveries WHERE binding=? AND status='running'").all(id)) {
      if (run) controller.stop(row.session, run);
    }
    const result = update(row, state, state === 'cancelled' ? '飞书绑定已取消。' : '飞书已解除绑定。');
    if (row.app_id) await clearSecret(secretKind, reference(id));
    return result;
  }

  function list(user) {
    if (owner() !== user) return [];
    return statement('SELECT * FROM feishu_bot_bindings WHERE owner=? ORDER BY rowid DESC').all(user)
      .map(row => expire(row));
  }

  function find(user, id) {
    const row = findRow(user, id);
    return row ? expire(row) : undefined;
  }

  async function drain() {
    const user = owner();
    if (!current(user)) return;
    if (previousOwner && previousOwner !== user) invalidate();
    previousOwner = user;
    if (draining) return draining;
    draining = track(async () => {
      for (const row of statement("SELECT * FROM feishu_bot_bindings WHERE owner=? AND status='pending'").all(user)) {
        if (!current(user)) return;
        await status(user, row.id);
      }
      for (const row of activeFor(user)) {
        if (!isActive(user, row.id)) return;
        let socket = sockets.get(row.id);
        if (!socket?.ready) {
          try {
            const secret = await resolveSecret(secretKind, reference(row.id));
            if (!isActive(user, row.id)) return;
            await open(row, secret);
          } catch {
            update(row, 'authorization_expired', '飞书凭据已失效，请重新扫码绑定。');
            continue;
          }
          socket = sockets.get(row.id);
        }
        if (!socket?.ready) continue;
        const pending = statement("SELECT * FROM feishu_bot_deliveries WHERE binding=? AND status IN ('queued','running') ORDER BY rowid LIMIT 30").all(row.id);
        for (const delivery of pending) {
          if (!isActive(user, row.id)) return;
          let run = delivery.run;
          if (!run) {
            registerSession(row.owner, row.session);
            if (!controller.listSessions().some(item => item.id === row.session)) controller.createSession({id: row.session, title: '飞书私聊'});
            run = controller.send(row.session, delivery.text, {dispatchId: 'feishu:' + row.id + ':' + delivery.id}).runId;
            statement("UPDATE feishu_bot_deliveries SET status='running',run=?,text=NULL WHERE binding=? AND id=?")
              .run(run, row.id, delivery.id);
          }
          const reply = controller.getRunReply(row.session, run, {maxBytes: replyLimit});
          if (!reply) continue;
          const text = reply.text?.trim() || (reply.status === 'failed' ? '这次未能生成回复，请重新发送。' : '本次任务已完成，请在铭荼会话中查看。');
          statement("UPDATE feishu_bot_deliveries SET status='sending' WHERE binding=? AND id=?").run(row.id, delivery.id);
          const abort = new AbortController();
          requests.set(row.id, abort);
          try {
            const secret = await resolveSecret(secretKind, reference(row.id));
            await api.reply(secret, {messageId: delivery.id, text, dispatchId: digest(row.id + ':' + delivery.id).slice(0, 40)}, abort.signal);
            if (!isActive(user, row.id) || abort.signal.aborted) return;
            statement("UPDATE feishu_bot_deliveries SET status='sent' WHERE binding=? AND id=?").run(row.id, delivery.id);
          } catch (error) {
            if (isActive(user, row.id) && !abort.signal.aborted) {
              const state = error.code === 'delivery_unknown' ? 'delivery_unknown' : 'failed';
              statement('UPDATE feishu_bot_deliveries SET status=?,text=NULL WHERE binding=? AND id=?').run(state, row.id, delivery.id);
              update(row, 'connected', state === 'delivery_unknown' ? '上一条飞书回复的送达状态待确认，请在铭荼会话中核对。' : '飞书回复发送失败，请在铭荼会话中查看生成结果。');
            }
          } finally { requests.delete(row.id); }
        }
      }
    }).finally(() => { draining = undefined; });
    return draining;
  }

  const onEvent = event => { if (event.kind === 'end') void drain()?.catch(() => {}); };
  controller.on('event', onEvent);

  function invalidate({stop = true} = {}) {
    for (const flow of flows.values()) flow.abort.abort();
    flows.clear();
    for (const socket of sockets.values()) socket.close();
    sockets.clear();
    for (const request of requests.values()) request.abort();
    if (stop && previousOwner) {
      for (const row of activeFor(previousOwner)) {
        for (const {run} of statement("SELECT run FROM feishu_bot_deliveries WHERE binding=? AND status='running'").all(row.id)) {
          if (run) controller.stop(row.session, run);
        }
      }
    }
    previousOwner = undefined;
  }

  async function close() {
    lifetime.abort();
    controller.off('event', onEvent);
    invalidate({stop: false});
    while (jobs.size) await Promise.allSettled([...jobs]);
    await api.close?.();
  }

  return {start, status, find, list, finish, cancel: (user, id) => finish(user, id, 'cancelled'),
    disconnect: (user, id) => finish(user, id, 'disconnected'), drain, invalidate, close};
}
