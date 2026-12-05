import {createHash, randomInt, randomUUID} from 'node:crypto';
import {connectorError} from './connector-feishu.mjs';
import {createWecomTransport, wecomCredentials} from './wecom-transport.mjs';

const qrLifetime = 5 * 60_000;
const pairLifetime = 5 * 60_000;
const secretKind = 'wecom-aibot';
const tokenPattern = /^[A-Za-z0-9_-]{1,160}$/u;
const hash = value => createHash('sha256').update(value).digest('hex');

export function initializeWecomBindings(db) {
  db.exec(`CREATE TABLE IF NOT EXISTS wecom_bindings (
    id TEXT PRIMARY KEY, owner TEXT NOT NULL, status TEXT NOT NULL, bot TEXT, session TEXT NOT NULL UNIQUE,
    sender TEXT, pair_hash TEXT, pair_expires INTEGER, message TEXT, created TEXT NOT NULL, updated TEXT NOT NULL
  );
  CREATE UNIQUE INDEX IF NOT EXISTS wecom_active_bot ON wecom_bindings(bot) WHERE status='connected';`);
  db.exec(`CREATE TABLE IF NOT EXISTS wecom_deliveries (
    binding TEXT NOT NULL REFERENCES wecom_bindings(id), id TEXT NOT NULL, sender TEXT NOT NULL,
    text TEXT, status TEXT NOT NULL, run TEXT, PRIMARY KEY(binding,id)
  );
  CREATE INDEX IF NOT EXISTS wecom_deliveries_state ON wecom_deliveries(binding,status);`);
}

export function createWecomBinding({db, transport = createWecomTransport(), now = Date.now, controller,
  owner, registerSession, resolveSecret, storeSecret, clearSecret}) {
  const lifetime = new AbortController();
  const flows = new Map();
  const sockets = new Map();
  const jobs = new Set();
  const requests = new Map();
  let draining = false;
  let previousOwner;
  const time = () => new Date(now()).toISOString();
  const statement = sql => db.prepare(sql);
  const findRow = (user, id) => statement('SELECT * FROM wecom_bindings WHERE owner=? AND id=?').get(user, id);
  const activeFor = user => statement("SELECT * FROM wecom_bindings WHERE owner=? AND status='connected'").all(user);
  const active = (user, id) => owner() === user && !lifetime.signal.aborted && findRow(user, id)?.status === 'connected';

  function track(operation) {
    const job = Promise.resolve().then(operation);
    jobs.add(job);
    void job.finally(() => jobs.delete(job)).catch(() => {});
    return job;
  }

  function publicResult(row, includeFlow = true) {
    if (!row) return undefined;
    const flow = includeFlow ? flows.get(row.id) : undefined;
    return {
      id: row.id, platform: 'wecom', status: row.status,
      ...(flow ? {qrUrl: flow.qrUrl, expiresAt: new Date(flow.expiresAt).toISOString()} : {}),
      ...(row.sender ? {providerRef: row.sender} : {}),
      ...(flow?.pairCode ? {pairingCode: flow.pairCode} : {}),
      ...(row.message ? {message: row.message} : {}),
      createdAt: row.created, updatedAt: row.updated,
    };
  }

  function mark(row, status, message = null, sender = row.sender) {
    statement('UPDATE wecom_bindings SET status=?,message=?,sender=?,updated=? WHERE id=?')
      .run(status, message, sender, time(), row.id);
    return publicResult(findRow(row.owner, row.id));
  }

  function expire(row) {
    const flow = flows.get(row.id);
    if (['pending', 'scanning'].includes(row.status) && (!flow || flow.expiresAt <= now())) {
      flow?.abort.abort();
      flows.delete(row.id);
      sockets.get(row.id)?.close();
      sockets.delete(row.id);
      return mark(row, 'expired', '企业微信二维码或配对码已过期，请重新扫码。');
    }
    return publicResult(row);
  }

  function validateMessage(row, value) {
    if (owner() !== row.owner || lifetime.signal.aborted || !value || typeof value !== 'object' || !tokenPattern.test(value.id ?? '') ||
        !tokenPattern.test(value.sender ?? '') || typeof value.text !== 'string' || !value.text.trim() ||
        Buffer.byteLength(value.text) > 65_536) return;
    const fresh = findRow(row.owner, row.id);
    if (fresh.status === 'scanning') {
      const pair = /^绑定\s+(\d{8})$/u.exec(value.text.trim());
      const flow = flows.get(row.id);
      if (pair && flow && flow.pairExpires > now() &&
          hash(pair[1]) === fresh.pair_hash) {
        mark(fresh, 'connected', '绑定成功。此企业微信私聊已关联铭荼。', value.sender);
        flow.pairCode = undefined;
        return;
      }
      return;
    }
    if (fresh.status !== 'connected' || fresh.sender !== value.sender) return;
    statement('INSERT OR IGNORE INTO wecom_deliveries(binding,id,sender,text,status) VALUES(?,?,?,? ,\'queued\')')
      .run(row.id, hash(value.id), value.sender, value.text.trim());
  }

  function open(row, secret) {
    if (owner() !== row.owner || lifetime.signal.aborted || !['scanning', 'connected'].includes(findRow(row.owner, row.id)?.status) || sockets.has(row.id)) return;
    let socket;
    try {
      socket = transport.connect(secret, {onMessage: value => validateMessage(row, value),
        onClose: reason => {
          if (sockets.get(row.id) !== socket) return;
          sockets.delete(row.id);
          if (active(row.owner, row.id)) mark(findRow(row.owner, row.id), reason === 'replaced' ? 'failed' : 'connected',
            reason === 'replaced' ? '机器人已在另一处连接，请解除旧实例后重新绑定。' : '企业微信连接已断开，正在尝试恢复。');
        }});
    } catch {
      mark(row, 'failed', '无法建立企业微信 Bot 连接，请重试扫码。');
      return;
    }
    sockets.set(row.id, socket);
  }

  async function start(user) {
    if (owner() !== user) throw connectorError('authorization_required', '请先登录 SCA 账户。');
    if (!tokenPattern.test(user ?? '')) throw connectorError('invalid_input', 'SCA 账户标识无效。');
    const existing = statement(`SELECT * FROM wecom_bindings WHERE owner=?
      AND status IN ('pending','scanning','connected','failed') ORDER BY rowid DESC LIMIT 1`).get(user);
    if (existing) {
      const result = expire(existing);
      if (['pending', 'scanning', 'connected', 'failed'].includes(result.status)) return result;
    }
    let started;
    try { started = await transport.start(lifetime.signal); }
    catch { throw connectorError('upstream_error', '无法创建企业微信二维码，请稍后重试。'); }
    if (owner() !== user || lifetime.signal.aborted) throw connectorError('authorization_required', 'SCA 账户已切换，请重新扫码。');
    const id = randomUUID();
    const timestamp = time();
    statement('INSERT INTO wecom_bindings(id,owner,status,session,created,updated) VALUES(?,?,?,?,?,?)')
      .run(id, user, 'pending', randomUUID(), timestamp, timestamp);
    flows.set(id, {code: started.code, qrUrl: started.qrUrl, expiresAt: now() + qrLifetime, abort: new AbortController()});
    return publicResult(findRow(user, id));
  }

  async function status(user, id) {
    const row = findRow(user, id);
    if (!row) throw connectorError('not_found', '找不到企业微信绑定。');
    if (owner() !== user) throw connectorError('authorization_required', '请先登录对应的 SCA 账户。');
    const current = expire(row);
    if (current.status !== 'pending') return publicResult(findRow(user, id));
    const flow = flows.get(id);
    if (!flow || flow.polling) return current;
    flow.polling = true;
    return track(async () => {
      try {
        const result = await transport.status(flow.code, flow.abort.signal);
        if (flows.get(id) !== flow || lifetime.signal.aborted || owner() !== user) return publicResult(findRow(user, id));
        if (flow.expiresAt <= now() || result.status === 'expired') return expire({...row, status: 'pending'});
        if (result.status !== 'success') return publicResult(row);
        const secret = wecomCredentials(result.credentials);
        const reference = 'wc_' + id;
        try { await storeSecret(secretKind, reference, JSON.stringify(secret)); }
        catch { return mark(row, 'failed', '无法存储企业微信 Bot 凭据，请确认系统密钥环可用后重试。'); }
        if (owner() !== user || lifetime.signal.aborted) {
          await clearSecret(secretKind, reference).catch(() => {});
          return publicResult(findRow(user, id));
        }
        const pairCode = String(randomInt(0, 100_000_000)).padStart(8, '0');
        const expiresAt = Math.min(flow.expiresAt, now() + pairLifetime);
        statement('UPDATE wecom_bindings SET bot=?,status=\'scanning\',pair_hash=?,pair_expires=?,message=?,updated=? WHERE id=?')
          .run(secret.botId, hash(pairCode), expiresAt, '请使用企业微信扫描后，在机器人私聊中发送 绑定 ' + pairCode, time(), id);
        flow.pairCode = pairCode;
        flow.pairExpires = expiresAt;
        flow.credentials = secret;
        flow.qrUrl = undefined;
        open(findRow(user, id), secret);
        return publicResult(findRow(user, id));
      } catch {
        if (flow.abort.signal.aborted || flows.get(id) !== flow) return publicResult(findRow(user, id));
        return publicResult(row);
      } finally { flow.polling = false; }
    });
  }

  async function find(user, id) {
    const row = findRow(user, id);
    if (!row) return undefined;
    const result = ['pending', 'scanning'].includes(row.status) ? await status(user, id) : publicResult(row);
    return result;
  }

  async function finish(user, id, state = 'disconnected') {
    if (!['cancelled', 'disconnected'].includes(state)) throw connectorError('invalid_input', '企业微信绑定状态无效。');
    const row = findRow(user, id);
    if (!row) throw connectorError('not_found', '找不到企业微信绑定。');
    flows.get(id)?.abort.abort();
    flows.delete(id);
    sockets.get(id)?.close();
    sockets.delete(id);
    for (const key of [id, id + ':reply']) requests.get(key)?.abort();
    statement('UPDATE wecom_deliveries SET status=?,text=NULL WHERE binding=? AND status IN (\'queued\',\'running\')')
      .run(state, id);
    const result = mark(row, state, state === 'cancelled' ? '绑定已取消。' : '企业微信已解除绑定。');
    if (row.bot) await clearSecret(secretKind, 'wc_' + id);
    return result;
  }

  function list(user) {
    if (owner() !== user) return [];
    return statement('SELECT * FROM wecom_bindings WHERE owner=? ORDER BY rowid DESC').all(user).map(row => expire(row));
  }

  function drain() {
    const user = owner();
    if (draining || lifetime.signal.aborted || !user) return draining;
    if (previousOwner && previousOwner !== user) invalidate();
    previousOwner = user;
    draining = track(async () => {
      for (const row of statement("SELECT * FROM wecom_bindings WHERE owner=? AND status IN ('pending','scanning')").all(user)) {
        if (!activeOwner(user)) return;
        await status(user, row.id);
      }
      for (const row of activeFor(user)) {
        if (!active(user, row.id)) return;
        let socket = sockets.get(row.id);
        if (!socket?.ready) {
          try {
            const secret = await resolveSecret(secretKind, 'wc_' + row.id);
            if (!active(user, row.id)) return;
            open(row, secret);
          } catch { mark(row, 'authorization_expired', '企业微信授权已失效，请重新扫码。'); continue; }
          socket = sockets.get(row.id);
        }
        if (!socket?.ready) continue;
        const pending = statement("SELECT * FROM wecom_deliveries WHERE binding=? AND status IN ('queued','running') ORDER BY rowid LIMIT 50").all(row.id);
        for (const message of pending) {
          if (!active(user, row.id)) return;
          let run = message.run;
          if (!run) {
            registerSession(row.owner, row.session);
            if (!controller.listSessions().some(item => item.id === row.session)) controller.createSession({id: row.session, title: '企业微信私聊'});
            run = controller.send(row.session, message.text, {dispatchId: 'wecom:' + row.id + ':' + message.id}).runId;
            statement("UPDATE wecom_deliveries SET status='running',run=?,text=NULL WHERE binding=? AND id=?").run(run, row.id, message.id);
          }
          const reply = controller.getRunReply(row.session, run, {maxBytes: 11_500});
          if (!reply) continue;
          const text = reply.text?.trim() || (reply.status === 'failed' ? '这次未能生成回复，请重新发送。' : '本次任务已完成，请在铭荼中查看。');
          statement("UPDATE wecom_deliveries SET status='sending' WHERE binding=? AND id=?").run(row.id, message.id);
          const abort = new AbortController();
          requests.set(row.id + ':reply', abort);
          try {
            await socket.send(message.sender, text);
            if (!active(user, row.id) || abort.signal.aborted) return;
            statement("UPDATE wecom_deliveries SET status='sent' WHERE binding=? AND id=?").run(row.id, message.id);
          } catch {
            if (active(user, row.id) && !abort.signal.aborted) {
              statement("UPDATE wecom_deliveries SET status='delivery_unknown',text=NULL WHERE binding=? AND id=?").run(row.id, message.id);
              mark(row, 'connected', '上一条回复的送达状态待确认，请在铭荼会话中核对。');
            }
          } finally { requests.delete(row.id + ':reply'); }
        }
      }
    }).finally(() => { draining = false; });
    return draining;
  }

  const onEvent = event => { if (event.kind === 'end') void drain()?.catch(() => {}); };
  controller.on('event', onEvent);
  function activeOwner(user) { return owner() === user && !lifetime.signal.aborted; }
  function invalidate({stop = true} = {}) {
    for (const flow of flows.values()) flow.abort.abort();
    flows.clear();
    for (const [id, socket] of sockets) {
      const row = statement('SELECT * FROM wecom_bindings WHERE id=?').get(id);
      socket.close();
      if (row?.status === 'scanning') mark(row, 'cancelled', 'SCA 账户已切换，请重新扫码。');
    }
    sockets.clear();
    for (const request of requests.values()) request.abort();
    if (stop && previousOwner) {
      for (const row of activeFor(previousOwner)) {
        for (const {run} of statement("SELECT run FROM wecom_deliveries WHERE binding=? AND status='running'").all(row.id)) {
          controller.stop(row.session, run);
        }
      }
    }
    previousOwner = undefined;
  }
  async function close() {
    lifetime.abort();
    controller.off('event', onEvent);
    invalidate({stop: false});
    await Promise.allSettled(jobs);
    await transport.close?.();
  }

  return {start, status, find, list, finish, cancel: (user, id) => finish(user, id, 'cancelled'),
    disconnect: (user, id) => finish(user, id, 'disconnected'), drain, invalidate, close};
}
