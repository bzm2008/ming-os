import { createHash, randomInt, randomUUID, timingSafeEqual } from 'node:crypto';
import { connectorError } from './connector-feishu.mjs';
import { createQqBot, qqCredentials } from './qq-bot.mjs';

const kind = 'qq-bot';
const pendingStates = new Set(['pending', 'pairing_required']);
const pairingLifetime = 10 * 60_000;
const replyLimit = 11_500;
const reference = id => 'qq_' + id;
const digest = value => createHash('sha256').update(value).digest();

export function initializeQqBindings(db) {
  db.exec(`
    CREATE TABLE IF NOT EXISTS qq_bindings (
      id TEXT PRIMARY KEY, owner TEXT NOT NULL, status TEXT NOT NULL, appId TEXT,
      session TEXT NOT NULL UNIQUE, peer TEXT, codeHash BLOB, error TEXT, createdAt TEXT NOT NULL, updatedAt TEXT NOT NULL
    );
    CREATE UNIQUE INDEX IF NOT EXISTS qq_active_bot ON qq_bindings(appId) WHERE status IN ('pairing_required','connected');
    CREATE TABLE IF NOT EXISTS qq_deliveries (
      binding TEXT NOT NULL REFERENCES qq_bindings(id), key TEXT NOT NULL, message TEXT,
      text TEXT, status TEXT NOT NULL, run TEXT, PRIMARY KEY(binding,key)
    );
    CREATE INDEX IF NOT EXISTS qq_deliveries_state ON qq_deliveries(binding,status);
  `);
}

export function createQqBinding({db, fetch, socket, now = Date.now,
  controller, owner, registerSession, resolveSecret, storeSecret, clearSecret, api = createQqBot({fetch, socket, now})}) {
  const flows = new Map();
  const gateways = new Map();
  const retry = new Map();
  const starts = new Map();
  const polls = new Map();
  const jobs = new Set();
  const lifetime = new AbortController();
  let previousOwner;
  let receiving;
  let sending;
  let epoch = new AbortController();
  const time = () => new Date(now()).toISOString();
  const statement = sql => db.prepare(sql);
  const find = (user, id) => statement('SELECT * FROM qq_bindings WHERE owner=? AND id=?').get(user, id);
  const activeFor = user => statement("SELECT * FROM qq_bindings WHERE owner=? AND status IN ('connected','pairing_required')").all(user);
  const isCurrent = user => typeof user === 'string' && user.length > 0 && owner() === user && !lifetime.signal.aborted;

  function track(work) {
    const job = Promise.resolve().then(work);
    jobs.add(job);
    void job.finally(() => jobs.delete(job)).catch(() => {});
    return job;
  }

  function view(row, showPairing = false) {
    const flow = flows.get(row.id);
    return {
      id: row.id, platform: 'qq', status: row.status,
      ...(row.status === 'pending' && flow?.qrUrl ? {qrUrl: flow.qrUrl} : {}),
      ...(pendingStates.has(row.status) && flow?.expiresAt ? {expiresAt: new Date(flow.expiresAt).toISOString()} : {}),
      ...(showPairing && row.status === 'pairing_required' && flow?.pairingCode ? {pairingCode: flow.pairingCode} : {}),
      ...(row.appId ? {providerRef: row.appId, accountLabel: 'QQ 机器人 ' + row.appId} : {}),
      ...(row.error ? {message: row.error} : {}),
      createdAt: row.createdAt, updatedAt: row.updatedAt,
    };
  }

  function update(row, status, error = null) {
    statement('UPDATE qq_bindings SET status=?,error=?,updatedAt=? WHERE id=?').run(status, error, time(), row.id);
    return view(find(row.owner, row.id));
  }

  function closeGateway(id) {
    const gateway = gateways.get(id);
    gateways.delete(id);
    retry.delete(id);
    gateway?.close();
  }

  function clearFlow(id) {
    flows.get(id)?.abort.abort();
    flows.delete(id);
  }

  function expire(row) {
    clearFlow(row.id);
    closeGateway(row.id);
    statement('UPDATE qq_bindings SET status=?,codeHash=NULL,error=?,updatedAt=? WHERE id=?')
      .run('expired', 'QQ 绑定已过期，请重新扫码。', time(), row.id);
    const expired = view(find(row.owner, row.id));
    if (row.appId) void track(() => clearSecret(kind, reference(row.id))).catch(() => {});
    return expired;
  }

  function fresh(row) {
    const flow = flows.get(row.id);
    if (pendingStates.has(row.status) && (!flow || flow.expiresAt <= now())) {
      expire(row);
      return find(row.owner, row.id);
    }
    return row;
  }

  function lookup(user, id) {
    if (typeof id !== 'string' || !/^[A-Za-z0-9_-]{1,160}$/u.test(id)) throw connectorError('invalid_input', 'QQ 绑定参数无效。');
    const row = find(user, id);
    if (!row) throw connectorError('not_found', '找不到 QQ 机器人绑定。');
    return fresh(row);
  }

  function start(user) {
    if (!isCurrent(user)) throw connectorError('authorization_required', '请先登录 SCA 账户。');
    if (starts.has(user)) return starts.get(user);
    const job = track(async () => {
      const prior = statement("SELECT * FROM qq_bindings WHERE owner=? AND status IN ('pending','pairing_required','connected') ORDER BY rowid DESC LIMIT 1").get(user);
      const row = prior && fresh(prior);
      if (row && (pendingStates.has(row.status) || row.status === 'connected')) return view(row);
      const signal = epoch.signal;
      const qr = await api.start(signal);
      if (!isCurrent(user) || signal.aborted) throw connectorError('authorization_required', 'SCA 账户已切换，请重新扫码。');
      const id = randomUUID();
      const timestamp = time();
      statement('INSERT INTO qq_bindings(id,owner,status,session,createdAt,updatedAt) VALUES(?,?,?,?,?,?)')
        .run(id, user, 'pending', randomUUID(), timestamp, timestamp);
      flows.set(id, {...qr, owner: user, expiresAt: now() + pairingLifetime, abort: new AbortController()});
      return view(find(user, id));
    }).finally(() => starts.delete(user));
    starts.set(user, job);
    return job;
  }

  function acceptMessage(row, message) {
    if (!isCurrent(row.owner)) return;
    const current = fresh(find(row.owner, row.id));
    const key = digest(message.id).toString('hex');
    if (current.status === 'pairing_required') {
      const code = flows.get(row.id)?.pairingCode;
      if (!/^\d{8}$/u.test(message.text) || !current.codeHash ||
          !timingSafeEqual(current.codeHash, digest(message.text))) return;
      db.exec('SAVEPOINT qq_pairing');
      try {
        // Remember the pairing message id, including reconnect replays of the same event.
        statement("INSERT OR IGNORE INTO qq_deliveries(binding,key,status) VALUES(?,?,'paired')").run(row.id, key);
        statement("UPDATE qq_bindings SET status='connected',peer=?,error=NULL,updatedAt=? WHERE id=?")
          .run(message.peer, time(), row.id);
        db.exec('RELEASE qq_pairing');
      } catch (error) {
        db.exec('ROLLBACK TO qq_pairing; RELEASE qq_pairing');
        throw error;
      }
      clearFlow(row.id);
      return;
    }
    if (current.status !== 'connected' || current.peer !== message.peer) return;
    if (/^\d{8}$/u.test(message.text) && current.codeHash &&
        timingSafeEqual(current.codeHash, digest(message.text))) return;
    statement("INSERT OR IGNORE INTO qq_deliveries(binding,key,message,text,status) VALUES(?,?,?,?,'queued')")
      .run(row.id, key, message.id, message.text);
    void drainReplies().catch(() => {});
  }

  async function restoreGateway(row) {
    if (gateways.has(row.id) || !isCurrent(row.owner)) return;
    const prior = retry.get(row.id);
    if (prior?.until > now()) return;
    const signal = epoch.signal;
    let credentials;
    try { credentials = qqCredentials(await resolveSecret(kind, reference(row.id))); }
    catch {
      if (isCurrent(row.owner) && !signal.aborted) retry.set(row.id, {until: now() + 5000, resume: prior?.resume});
      return;
    }
    if (!isCurrent(row.owner) || signal.aborted) return;
    let gateway;
    try {
      gateway = await api.open(credentials, {
        signal, resume: prior?.resume,
        onMessage: message => acceptMessage(row, message),
        onClose: () => {
          if (gateways.get(row.id) !== gateway || !isCurrent(row.owner) || signal.aborted) return;
          gateways.delete(row.id);
          retry.set(row.id, {until: now() + 5000, resume: gateway.resume()});
        },
      });
      if (signal.aborted || !isCurrent(row.owner) || !['pairing_required', 'connected'].includes(find(row.owner, row.id)?.status)) {
        gateway.close();
        return;
      }
      if (gateway.closed) {
        retry.set(row.id, {until: now() + 5000, resume: gateway.resume()});
        return;
      }
      gateways.set(row.id, gateway);
      retry.delete(row.id);
    } catch (error) {
      if (!isCurrent(row.owner) || signal.aborted) return;
      if (error?.code === 'authorization_expired') {
        clearFlow(row.id);
        update(row, 'authorization_expired', 'QQ 机器人授权已过期，请重新扫码。');
        await clearSecret(kind, reference(row.id)).catch(() => {});
      } else {
        retry.set(row.id, {until: now() + 5000, resume: prior?.resume});
      }
    }
  }

  function status(user, id) {
    const row = lookup(user, id);
    if (row.status !== 'pending') return view(row);
    if (polls.has(id)) return polls.get(id);
    const flow = flows.get(id);
    const job = track(async () => {
      let value;
      try { value = await api.poll(flow, flow.abort.signal); }
      catch {
        if (flows.get(id) !== flow || !isCurrent(user)) return view(find(user, id));
        return {...view(fresh(find(user, id))), message: 'QQ 绑定服务暂不可用，正在重试。'};
      }
      if (flows.get(id) !== flow || !isCurrent(user)) return view(find(user, id));
      if (flow.expiresAt <= now() || value.status === 3) return expire(row);
      if (value.status !== 2) return view(row);
      const {appId} = value.credentials;
      if (statement("SELECT 1 FROM qq_bindings WHERE appId=? AND status IN ('pairing_required','connected')").get(appId)) {
        clearFlow(id);
        return update(row, 'failed', '这个 QQ 机器人已有绑定，请先解除原有绑定。');
      }
      try { await storeSecret(kind, reference(id), JSON.stringify(value.credentials)); }
      catch {
        if (flows.get(id) !== flow || !isCurrent(user)) return view(find(user, id));
        clearFlow(id);
        return update(row, 'failed', '无法安全保存 QQ 授权，请确认系统密钥环可用后重新扫码。');
      }
      try {
        if (flows.get(id) !== flow || !isCurrent(user)) return view(find(user, id));
        if (flow.expiresAt <= now()) return expire(row);
        const pairingCode = String(randomInt(0, 100_000_000)).padStart(8, '0');
        statement("UPDATE qq_bindings SET appId=?,status='pairing_required',codeHash=?,error=NULL,updatedAt=? WHERE id=?")
          .run(appId, digest(pairingCode), time(), id);
        flows.set(id, {...flow, pairingCode});
        return view(find(user, id), true);
      } catch (error) {
        if (error?.errcode !== 2067) throw error;
        clearFlow(id);
        return update(row, 'failed', '这个 QQ 机器人已有绑定，请先解除原有绑定。');
      } finally {
        if (!['pairing_required', 'connected'].includes(find(user, id)?.status)) {
          await clearSecret(kind, reference(id)).catch(() => {});
        }
      }
    }).finally(() => polls.delete(id));
    polls.set(id, job);
    return job;
  }

  function stopRuns(row) {
    for (const {run} of statement("SELECT run FROM qq_deliveries WHERE binding=? AND status='running'").all(row.id)) {
      controller.stop(row.session, run);
    }
  }

  async function finish(user, id, next) {
    const row = lookup(user, id);
    if (!['cancelled', 'disconnected'].includes(next)) throw connectorError('invalid_input', 'QQ 解绑状态无效。');
    if (row.status === 'connected' && next === 'cancelled') throw connectorError('invalid_input', '请使用解除绑定。');
    clearFlow(id);
    closeGateway(id);
    const result = update(row, next);
    stopRuns(row);
    statement('UPDATE qq_bindings SET peer=NULL,codeHash=NULL WHERE id=?').run(id);
    statement("UPDATE qq_deliveries SET status='disconnected',text=NULL,message=NULL WHERE binding=? AND status IN ('queued','running','sending')").run(id);
    if (row.appId) await clearSecret(kind, reference(id));
    return result;
  }

  async function sendReply(row, delivery) {
    const current = find(row.owner, row.id);
    if (!isCurrent(row.owner) || current.status !== 'connected') return;
    const gateway = gateways.get(row.id);
    if (!gateway || gateway.closed) return;
    let run = delivery.run;
    if (!run) {
      registerSession(row.owner, row.session);
      if (!controller.listSessions().some(item => item.id === row.session)) controller.createSession({id: row.session, title: 'QQ 私聊'});
      run = controller.send(row.session, delivery.text, {dispatchId: 'qq:' + row.id + ':' + delivery.key}).runId;
      statement("UPDATE qq_deliveries SET status='running',run=?,text=NULL WHERE binding=? AND key=?")
        .run(run, row.id, delivery.key);
    }
    const reply = controller.getRunReply(row.session, run, {maxBytes: replyLimit});
    if (!reply) return;
    const finishDelivery = status => statement("UPDATE qq_deliveries SET status=?,message=NULL WHERE binding=? AND key=? AND status='sending'")
      .run(status, row.id, delivery.key);
    statement("UPDATE qq_deliveries SET status='sending' WHERE binding=? AND key=?").run(row.id, delivery.key);
    try {
      await gateway.reply(current.peer, delivery.message, reply.text?.trim() ||
        (reply.status === 'failed' ? '这次未能生成回复，请重新发送。' : '本次任务已结束，可在铭荼中查看。'));
      finishDelivery('sent');
    } catch {
      if (finishDelivery('delivery_unknown').changes && find(row.owner, row.id)?.status === 'connected') {
        update(row, 'connected', '上一条 QQ 回复的送达状态待确认，可在铭荼中查看生成结果。');
      }
    }
  }

  function drainReplies() {
    const user = owner();
    if (sending || !isCurrent(user)) return sending;
    sending = track(async () => {
      try {
        for (const row of activeFor(user).filter(item => item.status === 'connected')) {
          if (!gateways.has(row.id)) continue;
          const interrupted = statement("UPDATE qq_deliveries SET status='delivery_unknown',message=NULL WHERE binding=? AND status='sending'");
          if (interrupted.run(row.id).changes) update(row, 'connected', '上一条 QQ 回复的送达状态待确认，可在铭荼中查看生成结果。');
          const pending = statement("SELECT * FROM qq_deliveries WHERE binding=? AND status IN ('running','queued') ORDER BY rowid LIMIT 30").all(row.id);
          for (const delivery of pending) await sendReply(row, delivery);
        }
      } finally { sending = undefined; }
    });
    return sending;
  }

  function drain() {
    const user = owner();
    if (!isCurrent(user)) return;
    if (previousOwner && previousOwner !== user) invalidate();
    previousOwner = user;
    if (receiving) return receiving;
    receiving = track(async () => {
      try {
        for (const row of activeFor(user)) {
          const current = fresh(row);
          if (current.status === 'connected' || current.status === 'pairing_required') await restoreGateway(current);
        }
        await drainReplies();
      } finally { receiving = undefined; }
    });
    return receiving;
  }

  function invalidate({stop = true} = {}) {
    epoch.abort();
    epoch = new AbortController();
    for (const [id] of flows) {
      const row = statement('SELECT * FROM qq_bindings WHERE id=?').get(id);
      if (pendingStates.has(row?.status)) expire(row);
    }
    for (const [id] of gateways) closeGateway(id);
    retry.clear();
    if (stop && previousOwner) {
      for (const row of activeFor(previousOwner)) stopRuns(row);
    }
    previousOwner = undefined;
  }

  const onEvent = event => {
    if (event.kind === 'end') void drainReplies()?.catch(() => {});
  };
  controller.on('event', onEvent);
  async function close() {
    lifetime.abort();
    controller.off('event', onEvent);
    invalidate({stop: false});
    while (jobs.size) await Promise.allSettled([...jobs]);
  }

  function list(user) {
    return statement('SELECT * FROM qq_bindings WHERE owner=? ORDER BY rowid DESC').all(user)
      .map(row => view(fresh(row)));
  }

  function publicFind(user, id) {
    const row = find(user, id);
    return row ? view(fresh(row)) : undefined;
  }

  return {start, status, finish, list, find: publicFind, drain, invalidate, close};
}
