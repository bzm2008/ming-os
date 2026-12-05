import { createHash, randomUUID } from 'node:crypto';
import { connectorError } from './connector-feishu.mjs';
import { createWechatIlink, ilinkOrigin, ilinkUrl, incomingWechatText, wechatCredentials } from './wechat-ilink.mjs';

const qrLifetime = 5 * 60_000;
const kind = 'wechat-ilink';
const pendingStates = new Set(['pending', 'scanning', 'verification_required']);
const verifiedCode = /^\d{4,8}$/u;
const limitReply = 9_000;
const reference = id => 'wx_' + id;
const hash = value => createHash('sha256').update(value).digest('hex');

export function initializeWechatBindings(db) {
  db.exec(`
    CREATE TABLE IF NOT EXISTS wechat_bindings (
      id TEXT PRIMARY KEY, owner TEXT NOT NULL, status TEXT NOT NULL, bot TEXT, session TEXT NOT NULL UNIQUE,
      cursor TEXT NOT NULL DEFAULT '', message TEXT, created TEXT NOT NULL, updated TEXT NOT NULL
    );
    CREATE UNIQUE INDEX IF NOT EXISTS wechat_active_bot ON wechat_bindings(bot) WHERE status='connected';
    CREATE TABLE IF NOT EXISTS wechat_deliveries (
      binding TEXT NOT NULL REFERENCES wechat_bindings(id), id TEXT NOT NULL, text TEXT, context TEXT,
      status TEXT NOT NULL, run TEXT, PRIMARY KEY(binding,id)
    );
    CREATE INDEX IF NOT EXISTS wechat_deliveries_state ON wechat_deliveries(binding,status);
  `);
}

export function createWechatBinding({db, transaction, fetch, now, controller, owner, registerSession,
  resolveSecret, storeSecret, clearSecret}) {
  const api = createWechatIlink(fetch);
  const lifetime = new AbortController();
  const flows = new Map();
  const polling = new Map();
  const requests = new Map();
  const jobs = new Set();
  let previousOwner;
  let receiving;
  let sending;
  const time = () => new Date(now()).toISOString();
  const statement = sql => db.prepare(sql);
  const find = (user, id) => statement('SELECT * FROM wechat_bindings WHERE owner=? AND id=?').get(user, id);
  const active = (user, id) => owner() === user && !lifetime.signal.aborted && find(user, id)?.status === 'connected';
  const activeFor = user => statement("SELECT * FROM wechat_bindings WHERE owner=? AND status='connected'").all(user);
  const mark = (row, state, message = null) => statement('UPDATE wechat_bindings SET status=?,message=?,updated=? WHERE id=?')
    .run(state, message, time(), row.id);
  const deliveryDone = (row, delivery, status) =>
    statement('UPDATE wechat_deliveries SET status=?,text=NULL,context=NULL WHERE binding=? AND id=?').run(status, row.id, delivery.id);

  function update(row, state, message) {
    mark(row, state, message);
    return publicResult(find(row.owner, row.id));
  }

  function publicResult(row) {
    const flow = flows.get(row.id);
    return {
      id: row.id, platform: 'wechat', status: row.status,
      ...(flow ? {qrUrl: flow.qrUrl, expiresAt: new Date(flow.expiresAt).toISOString()} : {}),
      ...(row.bot ? {providerRef: row.bot} : {}),
      ...(row.message ? {message: row.message} : {}),
      createdAt: row.created, updatedAt: row.updated,
    };
  }

  function completeFlow(row, state, message) {
    flows.get(row.id)?.abort.abort();
    flows.delete(row.id);
    return update(row, state, message);
  }

  function refresh(row) {
    const flow = flows.get(row.id);
    if (pendingStates.has(row.status) && (!flow || flow.expiresAt <= now())) {
      completeFlow(row, 'expired', '微信二维码已过期，请重新扫码。');
      return find(row.owner, row.id);
    }
    return row;
  }

  function track(operation) {
    const job = Promise.resolve().then(operation);
    jobs.add(job);
    void job.finally(() => jobs.delete(job)).catch(() => {});
    return job;
  }

  function lookup(user, id) {
    const row = find(user, id);
    if (!row) throw connectorError('not_found', '找不到微信绑定。');
    return refresh(row);
  }

  function start(user) {
    return track(async () => {
      lifetime.signal.throwIfAborted();
      if (owner() !== user) throw connectorError('authorization_required', '请先登录 SCA 账户。');
      let row = statement(`SELECT * FROM wechat_bindings WHERE owner=?
        AND status IN ('pending','scanning','verification_required','connected') ORDER BY rowid DESC LIMIT 1`).get(user);
      if (row) {
        row = refresh(row);
        if (row.status === 'connected' || pendingStates.has(row.status)) return publicResult(row);
      }
      const {code, qrUrl} = await api.start(lifetime.signal).catch(() => {
        throw connectorError('upstream_error', '微信连接服务暂不可用。');
      });
      lifetime.signal.throwIfAborted();
      if (owner() !== user) throw connectorError('authorization_required', 'SCA 账户已切换，请重新扫码。');
      row = statement(`SELECT * FROM wechat_bindings WHERE owner=?
        AND status IN ('pending','scanning','verification_required','connected') ORDER BY rowid DESC LIMIT 1`).get(user);
      if (row && (row.status === 'connected' || flows.has(row.id))) return publicResult(refresh(row));
      const id = randomUUID();
      const timestamp = time();
      statement('INSERT INTO wechat_bindings(id,owner,status,session,created,updated) VALUES(?,?,?,?,?,?)')
        .run(id, user, 'pending', randomUUID(), timestamp, timestamp);
      flows.set(id, {code, qrUrl, origin: ilinkOrigin, expiresAt: now() + qrLifetime, abort: new AbortController()});
      return publicResult(find(user, id));
    });
  }

  async function connect(row, flow, result) {
    let secret;
    try {
      secret = wechatCredentials({token: result.bot_token, botId: result.ilink_bot_id,
        userId: result.ilink_user_id, origin: result.baseurl || flow.origin});
    } catch {
      return completeFlow(row, 'failed', '微信没有提供可用的绑定授权，请重新扫码。');
    }
    try {
      await storeSecret(kind, reference(row.id), JSON.stringify(secret));
    } catch {
      return flows.get(row.id) === flow ? completeFlow(row, 'failed', '无法保存微信授权。请确认系统密钥环可用后重新扫码。')
        : publicResult(find(row.owner, row.id));
    }
    try {
      if (flows.get(row.id) !== flow || lifetime.signal.aborted || owner() !== row.owner) return publicResult(find(row.owner, row.id));
      if (flow.expiresAt <= now()) return completeFlow(row, 'expired', '微信二维码已过期，请重新扫码。');
      statement("UPDATE wechat_bindings SET bot=?,status='connected',message=NULL,updated=? WHERE id=?")
        .run(secret.botId, time(), row.id);
      flow.abort.abort();
      flows.delete(row.id);
      return publicResult(find(row.owner, row.id));
    } catch (error) {
      if (error?.errcode !== 2067) throw error;
      return completeFlow(row, 'failed', '这个微信机器人已有绑定，请先解除原有绑定。');
    } finally {
      if (find(row.owner, row.id)?.status !== 'connected') await clearSecret(kind, reference(row.id)).catch(() => {});
    }
  }

  function status(user, id, code) {
    const row = lookup(user, id);
    if (code !== undefined && (!verifiedCode.test(code) || row.status !== 'verification_required')) {
      throw connectorError('invalid_input', '请输入手机微信显示的配对码。');
    }
    if (!pendingStates.has(row.status) || (row.status === 'verification_required' && code === undefined)) return publicResult(row);
    if (polling.has(id)) return polling.get(id);
    const flow = flows.get(id);
    const job = track(async () => {
      try {
        let result;
        try { result = await api.status(flow, code); }
        catch {
          if (flows.get(id) !== flow || lifetime.signal.aborted) return publicResult(find(user, id));
          return {...publicResult(refresh(find(user, id))), message: '微信连接暂时中断，正在等待重新连接。'};
        }
        if (flows.get(id) !== flow || lifetime.signal.aborted) return publicResult(find(user, id));
        if (owner() !== user) return completeFlow(row, 'cancelled', 'SCA 账户已切换，请重新扫码。');
        if (flow.expiresAt <= now()) return completeFlow(row, 'expired', '微信二维码已过期，请重新扫码。');
        switch (result.status) {
          case 'confirmed': return await connect(row, flow, result);
          case 'scaned': return update(row, 'scanning', '请在手机微信上确认绑定。');
          case 'need_verifycode': return update(row, 'verification_required',
            code ? '配对码有误，请重新输入手机微信显示的数字。' : '请输入手机微信显示的配对码。');
          case 'scaned_but_redirect':
            try { flow.origin = ilinkUrl('https://' + result.redirect_host); }
            catch { return completeFlow(row, 'failed', '微信返回了无效的连接地址，请重新扫码。'); }
            return update(row, 'scanning', '请在手机微信上确认绑定。');
          case 'expired': return completeFlow(row, 'expired', '微信二维码已过期，请重新扫码。');
          case 'verify_code_blocked': return completeFlow(row, 'failed', '配对码输入次数过多，请重新扫码。');
          case 'binded_redirect': return completeFlow(row, 'failed', '微信已关联机器人。请在微信解除原关联，再重新扫码。');
          case 'wait': return publicResult(lookup(user, id));
          default: return completeFlow(row, 'failed', '微信未能完成授权，请重新扫码。');
        }
      } finally {
        polling.delete(id);
      }
    });
    polling.set(id, job);
    return job;
  }

  async function finish(user, id, state) {
    const row = lookup(user, id);
    if (row.status === 'connected' && state === 'cancelled') throw connectorError('invalid_input', '请使用解除绑定。');
    const result = completeFlow(row, state);
    requests.get(id)?.abort();
    requests.get(id + ':reply')?.abort();
    if (state === 'disconnected') {
      stopRuns([row]);
      statement("UPDATE wechat_deliveries SET status='disconnected',text=NULL,context=NULL WHERE binding=?").run(id);
      if (row.bot) await clearSecret(kind, reference(id));
    }
    return result;
  }

  function list(user) {
    return statement('SELECT * FROM wechat_bindings WHERE owner=? ORDER BY rowid DESC').all(user)
      .map(row => publicResult(refresh(row)));
  }

  function stopRuns(rows) {
    for (const row of rows) {
      const running = statement("SELECT run FROM wechat_deliveries WHERE binding=? AND status='running'").all(row.id);
      for (const {run} of running) controller.stop(row.session, run);
    }
  }

  function invalidate({stop = true} = {}) {
    for (const [id, flow] of flows) {
      flow.abort.abort();
      const row = statement('SELECT * FROM wechat_bindings WHERE id=?').get(id);
      if (row) completeFlow(row, 'cancelled', 'SCA 账户已切换，请重新扫码。');
    }
    for (const request of requests.values()) request.abort();
    if (stop && previousOwner) stopRuns(activeFor(previousOwner));
    previousOwner = undefined;
  }

  async function receive(row) {
    if (!active(row.owner, row.id)) return;
    const abort = new AbortController();
    requests.set(row.id, abort);
    try {
      const secret = await resolveSecret(kind, reference(row.id));
      if (!active(row.owner, row.id) || abort.signal.aborted) return;
      const batch = await api.updates(secret, row.cursor, abort.signal);
      if (!active(row.owner, row.id) || abort.signal.aborted) return;
      if (batch.errcode === -14 || batch.ret === -14) {
        mark(row, 'authorization_expired', '微信授权已过期，请重新扫码。');
        await clearSecret(kind, reference(row.id));
        return;
      }
      if (batch.errcode || batch.ret || batch.msgs !== undefined && !Array.isArray(batch.msgs) ||
          batch.get_updates_buf !== undefined && (typeof batch.get_updates_buf !== 'string' || batch.get_updates_buf.length > 128_000)) {
        throw connectorError('upstream_error', '微信消息拉取失败。');
      }
      transaction(() => {
        const save = statement("INSERT OR IGNORE INTO wechat_deliveries(binding,id,text,context,status) VALUES(?,?,?,?,'queued')");
        for (const message of batch.msgs ?? []) {
          const item = incomingWechatText(message, secret);
          if (item) save.run(row.id, hash(item.id), item.text, item.context);
        }
        if (batch.get_updates_buf) statement('UPDATE wechat_bindings SET cursor=? WHERE id=?').run(batch.get_updates_buf, row.id);
      });
    } finally {
      requests.delete(row.id);
    }
  }

  async function send(row) {
    const pending = statement("SELECT * FROM wechat_deliveries WHERE binding=? AND status IN ('queued','running') ORDER BY rowid LIMIT 50").all(row.id);
    for (const message of pending) {
      if (!active(row.owner, row.id)) return;
      let run = message.run;
      if (!run) {
        registerSession(row.owner, row.session);
        if (!controller.listSessions().some(session => session.id === row.session)) {
          controller.createSession({id: row.session, title: '微信私聊'});
        }
        const response = controller.send(row.session, message.text, {dispatchId: 'wechat:' + row.id + ':' + message.id});
        run = response.runId;
        statement("UPDATE wechat_deliveries SET status='running',run=?,text=NULL WHERE binding=? AND id=?")
          .run(run, row.id, message.id);
      }
      const result = controller.getRunReply(row.session, run, {maxBytes: limitReply});
      if (!result) continue;
      let text = result.text?.trim() || (result.status === 'stopped' ? '本次生成已停止。'
        : result.status === 'failed' ? '这次未能生成回复，请重新发送。' : '本次任务已完成，请在铭荼中查看。');
      if ([...text].length > 3_500) text = [...text].slice(0, 3_450).join('') + '\n\n内容较长，完整回复可在铭荼中查看。';
      const secret = await resolveSecret(kind, reference(row.id));
      if (!active(row.owner, row.id)) return;
      statement("UPDATE wechat_deliveries SET status='sending' WHERE binding=? AND id=?").run(row.id, message.id);
      const abort = new AbortController();
      const signal = AbortSignal.any([abort.signal, lifetime.signal]);
      const requestKey = row.id + ':reply';
      requests.set(requestKey, abort);
      try {
        const result = await api.reply(secret, 'mingtea-' + hash(row.id + ':' + message.id).slice(0, 40), message.context, text, signal);
        if (!active(row.owner, row.id) || abort.signal.aborted) continue;
        deliveryDone(row, message, result.ret || result.errcode ? 'rejected' : 'sent');
        if (result.ret === -14 || result.errcode === -14) {
          mark(row, 'authorization_expired', '微信授权已过期，请重新扫码。');
          await clearSecret(kind, reference(row.id)).catch(() => {});
        } else if (result.ret || result.errcode) {
          mark(row, 'connected', '微信拒绝了上一条回复，可在会话中查看生成结果。');
        }
      } catch {
        if (find(row.owner, row.id)?.status === 'connected') {
          deliveryDone(row, message, 'delivery_unknown');
          mark(row, 'connected', '上一条微信回复的送达状态待确认，可在会话中查看生成结果。');
        }
      } finally {
        requests.delete(requestKey);
      }
    }
  }

  function drainReplies() {
    const user = owner();
    if (sending || lifetime.signal.aborted || !user) return sending;
    previousOwner = user;
    sending = track(async () => {
      try {
        for (const row of activeFor(user)) await send(row);
      } finally {
        sending = undefined;
      }
    });
    return sending;
  }

  function drain() {
    const user = owner();
    if (receiving || lifetime.signal.aborted || !user) return receiving;
    if (previousOwner && previousOwner !== user) invalidate();
    previousOwner = user;
    receiving = track(async () => {
      try {
        await drainReplies();
        for (const row of activeFor(user)) {
          if (!active(user, row.id)) return;
          // A send interrupted by process exit may already have reached the recipient.
          const uncertain = statement("UPDATE wechat_deliveries SET status='delivery_unknown',text=NULL,context=NULL WHERE binding=? AND status='sending'");
          if (!requests.has(row.id + ':reply') && uncertain.run(row.id).changes) {
            mark(row, 'connected', '上一条微信回复的送达状态待确认，可在会话中查看生成结果。');
          }
          await receive(row);
        }
        await drainReplies();
      } finally {
        receiving = undefined;
      }
    });
    return receiving;
  }

  const onEvent = event => {
    if (event.kind === 'end') void drainReplies()?.catch(() => {});
  };
  controller.on('event', onEvent);
  async function close() {
    lifetime.abort();
    controller.off('event', onEvent);
    invalidate({stop: false});
    await Promise.allSettled(jobs);
  }

  return {start, status, finish, list, find, drain, invalidate, close};
}
