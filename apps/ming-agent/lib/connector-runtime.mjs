import { createConnectorMcp } from './connector-mcp.mjs';
import { randomUUID } from 'node:crypto';
import { closeSync, lstatSync, openSync } from 'node:fs';
import { join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { stateDirectory } from './state.mjs';
import { isPrivateFile } from './private-path.mjs';
import { connectorError, createFeishuReader, documentInput, externalId, feishuReadMethod,
  normalizeFeishuMessage, verifyFeishuEvent } from './connector-feishu.mjs';
import { clearConnectorSecret, resolveConnectorSecret, storeConnectorSecret, secretKey } from './connector-secrets.mjs';
import { sendFeishuReply } from './connector-feishu-transport.mjs';
import { createConnectorWrites, feishuCreateMethod, validateConnectorMethod } from './connector-writes.mjs';
import { createImQueue, generateFeishuReply, initializeIm, validateReplyMode } from './connector-im.mjs';
import { createForgeReader, forgeReadMethods } from './connector-forge.mjs';
import { createImBinding, initializeImBindings } from './im-binding.mjs';
import { createWechatBinding, initializeWechatBindings } from './wechat-binding.mjs';
import { createWecomBinding, initializeWecomBindings } from './wecom-binding.mjs';
import { createQqBinding, initializeQqBindings } from './qq-binding.mjs';
import { createFeishuBotBinding, initializeFeishuBotBindings } from './feishu-bot-binding.mjs';

const requiredId = /^[A-Za-z0-9_-]{1,120}$/u;
const accountFields = 'id, label, credentialRef, enabled, connectorId';
const botFields = 'id, label, credentialRef, enabled, appId, tenantKey, botOpenId, directAllowlist, groupAllowlist, replyMode';

function invalid() { throw connectorError('invalid_input', '连接器配置无效。'); }
function absent() { throw connectorError('not_found', '找不到对应的连接器账号或飞书机器人。'); }
function denied() { throw connectorError('permission_denied', '该账号尚未启用或未授权此方法。'); }

function labelField(input) {
  if (typeof input.label !== 'string' || !input.label.trim() || input.label.length > 120 ||
      /[\x00-\x1f\x7f]/u.test(input.label)) invalid();
  return input.label.trim();
}

function allowlist(value, pattern) {
  if (!Array.isArray(value) || value.length > 200 || !value.every(item => externalId(item, pattern))) invalid();
  return JSON.stringify([...new Set(value)]);
}

function publicAccount(row) {
  return { ...row, enabled: Boolean(row.enabled) };
}

function publicBot(row) {
  return {
    ...row, enabled: Boolean(row.enabled), platform: 'feishu',
    directAllowlist: JSON.parse(row.directAllowlist), groupAllowlist: JSON.parse(row.groupAllowlist),
    canExecuteCommands: false,
  };
}

function openDatabase(path) {
  try { closeSync(openSync(path, 'wx', 0o600)); }
  catch (error) { if (error.code !== 'EEXIST') throw error; }
  const info = lstatSync(path);
  if (!isPrivateFile(info)) {
    throw connectorError('storage_unavailable', '连接器数据库必须为当前用户的私有文件。');
  }
  const db = new DatabaseSync(path);
  try {
    db.exec(`
      PRAGMA busy_timeout = 5000;
      PRAGMA journal_mode = WAL;
      PRAGMA foreign_keys = ON;
      CREATE TABLE IF NOT EXISTS connector_accounts (
        id TEXT PRIMARY KEY, label TEXT NOT NULL, credentialRef TEXT NOT NULL,
        enabled INTEGER NOT NULL, revision INTEGER NOT NULL DEFAULT 1
      );
      CREATE TABLE IF NOT EXISTS connector_grants (
        accountId TEXT NOT NULL REFERENCES connector_accounts(id) ON DELETE CASCADE,
        methodId TEXT NOT NULL, PRIMARY KEY(accountId, methodId)
      );
      CREATE TABLE IF NOT EXISTS connector_bots (
        id TEXT PRIMARY KEY, label TEXT NOT NULL, credentialRef TEXT NOT NULL, enabled INTEGER NOT NULL,
        appId TEXT NOT NULL, tenantKey TEXT NOT NULL, botOpenId TEXT NOT NULL,
        directAllowlist TEXT NOT NULL, groupAllowlist TEXT NOT NULL,
        revision INTEGER NOT NULL DEFAULT 1
      );
      CREATE TABLE IF NOT EXISTS connector_conversations (
        id TEXT PRIMARY KEY, botId TEXT NOT NULL REFERENCES connector_bots(id) ON DELETE CASCADE,
        conversationKey TEXT NOT NULL, UNIQUE(botId, conversationKey)
      );
      CREATE TABLE IF NOT EXISTS connector_inbox (
        id TEXT PRIMARY KEY, botId TEXT NOT NULL REFERENCES connector_bots(id) ON DELETE CASCADE,
        conversationId TEXT NOT NULL REFERENCES connector_conversations(id) ON DELETE CASCADE,
        eventId TEXT NOT NULL, messageId TEXT NOT NULL, senderId TEXT NOT NULL, text TEXT NOT NULL,
        receivedAt TEXT NOT NULL, UNIQUE(botId, eventId), UNIQUE(botId, messageId)
      );
      CREATE INDEX IF NOT EXISTS connector_inbox_bot ON connector_inbox(botId, receivedAt DESC);
    `);
  } catch (error) {
    db.close();
    throw error;
  }
  return db;
}

export function createConnectorRuntime(options = {}) {
  const {
    path = join(stateDirectory(), 'connectors.sqlite3'),
    fetch = globalThis.fetch,
    resolveSecret = resolveConnectorSecret,
    generateImReply = request => generateFeishuReply({...request, connect: options.connectSca}),
    sendImReply = request => sendFeishuReply({...request, fetch}),
    now = Date.now,
  } = options;
  const db = openDatabase(path);
  let closed = false;
  let closing;

  async function secret(kind, ref) {
    try { return await resolveSecret(kind, ref); }
    catch { throw connectorError('credentials_unavailable', '无法从系统密钥环读取连接器凭据。'); }
  }
  const reader = createFeishuReader({ fetch, now, resolveSecret: secret });
  const forge = createForgeReader({fetch, now, resolveSecret: secret});
  const methods = [feishuReadMethod, feishuCreateMethod, ...forgeReadMethods];

  function transaction(work) {
    db.exec('BEGIN IMMEDIATE');
    try {
      const result = work();
      db.exec('COMMIT');
      return result;
    } catch (error) {
      db.exec('ROLLBACK');
      throw error;
    }
  }

  function account(id) {
    if (!externalId(id, requiredId)) invalid();
    const row = db.prepare('SELECT * FROM connector_accounts WHERE id=?').get(id);
    if (!row) absent();
    return row;
  }

  function bot(id) {
    if (!externalId(id, requiredId)) invalid();
    const row = db.prepare('SELECT * FROM connector_bots WHERE id=?').get(id);
    if (!row) absent();
    return row;
  }

  try {
    transaction(() => {
      initializeIm(db);
      initializeImBindings(db);
      if (options.wechat) initializeWechatBindings(db);
      if (options.wecom) initializeWecomBindings(db);
      if (options.qq) initializeQqBindings(db);
      if (options.feishuBot) initializeFeishuBotBindings(db);
      if (!db.prepare('PRAGMA table_info(connector_accounts)').all().some(row => row.name === 'connectorId')) {
        db.exec("ALTER TABLE connector_accounts ADD COLUMN connectorId TEXT NOT NULL DEFAULT 'feishu'");
      }
    });
  } catch (error) {
    db.close();
    throw error;
  }
  const im = createImQueue({db, transaction, bot: id => publicBot(bot(id)), resolveSecret: secret,
    generate: generateImReply, send: sendImReply, now});
  const wechat = options.wechat ? createWechatBinding({...options.wechat, db, transaction, fetch, now,
    resolveSecret: secret, storeSecret: options.storeSecret ?? storeConnectorSecret,
    clearSecret: options.clearSecret ?? clearConnectorSecret}) : undefined;
  const wecom = options.wecom ? createWecomBinding({...options.wecom, db, fetch, now,
    resolveSecret: secret, storeSecret: options.storeSecret ?? storeConnectorSecret,
    clearSecret: options.clearSecret ?? clearConnectorSecret}) : undefined;
  const qq = options.qq ? createQqBinding({...options.qq, db, fetch, now,
    resolveSecret: secret, storeSecret: options.storeSecret ?? storeConnectorSecret,
    clearSecret: options.clearSecret ?? clearConnectorSecret}) : undefined;
  const feishuBot = options.feishuBot ? createFeishuBotBinding({...options.feishuBot, db, now,
    resolveSecret: secret, storeSecret: options.storeSecret ?? storeConnectorSecret,
    clearSecret: options.clearSecret ?? clearConnectorSecret}) : undefined;
  const localProviders = {...(options.providers ?? options.imProviders), ...(wechat ? {wechat} : {}),
    ...(wecom ? {wecom} : {}), ...(qq ? {qq} : {}), ...(feishuBot ? {feishu: feishuBot} : {})};
  const imBinding = createImBinding({db, fetch, imHubUrl: options.imHubUrl, imHubToken: options.imHubToken,
    imSession: options.imSession, providers: localProviders, now});
  for (const method of methods) validateConnectorMethod(method);
  const writes = createConnectorWrites({db, account, fetch, resolveSecret: secret, now});
  const mcp = createConnectorMcp({db, transaction, fetch, resolveSecret: secret,
    storeSecret: options.storeSecret ?? storeConnectorSecret,
    openExternal: options.openExternal ?? (async () => { throw connectorError('unsupported_action', '请在桌面端完成浏览器授权。'); }), now});

  function checkMethod(methodId, writeGrant = false) {
    const method = methods.find(entry => entry.methodId === methodId);
    if (!method || (method.actionClass === 'write' && !writeGrant)) {
      throw connectorError('unsupported_method', '此连接器不提供该方法。');
    }
    return method;
  }

  function connectorList() {
    const accounts = db.prepare('SELECT ' + accountFields + ' FROM connector_accounts ORDER BY rowid').all();
    const grants = db.prepare('SELECT accountId, methodId FROM connector_grants ORDER BY accountId, methodId').all();
    return { methods, accounts: accounts.map(row => ({
      ...publicAccount(row), allowedMethods: grants.filter(grant => grant.accountId === row.id).map(grant => grant.methodId),
    })) };
  }

  function saveAccount(input) {
    const label = labelField(input);
    if (input.enabled !== undefined && typeof input.enabled !== 'boolean') invalid();
    const id = input.id ?? randomUUID();
    transaction(() => {
      const previous = input.id === undefined ? null : account(id);
      const connectorId = input.connectorId ?? previous?.connectorId ?? 'feishu';
      if (!['feishu', 'github'].includes(connectorId) || (previous && previous.connectorId !== connectorId)) invalid();
      secretKey(connectorId === 'github' ? 'github' : 'feishu-doc', input.credentialRef);
      if (input.id === undefined) {
        db.prepare('INSERT INTO connector_accounts(id,label,credentialRef,enabled,connectorId) VALUES(?,?,?,?,?)')
          .run(id, label, input.credentialRef, Number(input.enabled === true), connectorId);
        return;
      }
      if (previous.credentialRef !== input.credentialRef) {
        db.prepare('DELETE FROM connector_grants WHERE accountId=?').run(id);
      }
      db.prepare('UPDATE connector_accounts SET label=?,credentialRef=?,enabled=?,revision=revision+1 WHERE id=?')
        .run(label, input.credentialRef, Number(input.enabled ?? Boolean(previous.enabled)), id);
    });
    reader.forget(id);
    return connectorList().accounts.find(row => row.id === id);
  }

  function removeAccount({ id }) {
    account(id);
    db.prepare('DELETE FROM connector_accounts WHERE id=?').run(id);
    reader.forget(id);
    return { id, removed: true };
  }

  function setGrant({ accountId, methodId, allowed }) {
    const method = checkMethod(methodId, true);
    if (typeof allowed !== 'boolean') invalid();
    transaction(() => {
      if (account(accountId).connectorId !== method.connectorId) denied();
      if (allowed) db.prepare('INSERT OR IGNORE INTO connector_grants VALUES(?,?)').run(accountId, methodId);
      else db.prepare('DELETE FROM connector_grants WHERE accountId=? AND methodId=?').run(accountId, methodId);
      db.prepare('UPDATE connector_accounts SET revision=revision+1 WHERE id=?').run(accountId);
    });
    if (!allowed) reader.forget(accountId);
    return { accountId, methodId, allowed };
  }

  function invoke({ accountId, methodId, input }) {
    const method = checkMethod(methodId);
    if (method.connectorId !== 'feishu' && accountId == null) return forge.read(methodId, input);
    const selected = account(accountId);
    if (selected.connectorId !== method.connectorId) denied();
    const checkGrant = () => {
      if (closed) denied();
      const current = db.prepare('SELECT enabled, revision FROM connector_accounts WHERE id=?').get(accountId);
      if (!current?.enabled || current.revision !== selected.revision ||
          !db.prepare('SELECT 1 FROM connector_grants WHERE accountId=? AND methodId=?').get(accountId, methodId)) denied();
    };
    checkGrant();
    return method.connectorId === 'feishu' ? reader.read(selected, documentInput(input), checkGrant)
      : forge.read(methodId, input, publicAccount(selected), checkGrant);
  }

  function listBots() {
    return db.prepare('SELECT ' + botFields + ' FROM connector_bots ORDER BY rowid').all().map(publicBot);
  }

  function saveBot(input) {
    const label = labelField(input);
    secretKey('feishu-im', input.credentialRef);
    if (input.canExecuteCommands !== undefined && input.canExecuteCommands !== false ||
        input.enabled !== undefined && typeof input.enabled !== 'boolean' ||
        !externalId(input.appId, /^cli_[A-Za-z0-9_-]{1,120}$/u) ||
        !externalId(input.tenantKey, requiredId) ||
        !externalId(input.botOpenId, /^ou_[A-Za-z0-9_-]{1,120}$/u)) invalid();
    const direct = allowlist(input.directAllowlist ?? [], /^ou_[A-Za-z0-9_-]{1,120}$/u);
    const groups = allowlist(input.groupAllowlist ?? [], /^oc_[A-Za-z0-9_-]{1,120}$/u);
    const id = input.id ?? randomUUID();
    const fields = [label, input.credentialRef, input.appId, input.tenantKey, input.botOpenId, direct, groups];
    return transaction(() => {
      const previous = input.id === undefined ? undefined : bot(id);
      const mode = validateReplyMode(input.replyMode ?? previous?.replyMode ?? 'inbox');
      if (mode === 'auto' && input.confirmAuto !== true) {
        const previouslyAllowed = JSON.parse(previous?.directAllowlist ?? '[]');
        if (previous?.replyMode !== 'auto' || previous.credentialRef !== input.credentialRef ||
            JSON.parse(direct).some(sender => !previouslyAllowed.includes(sender))) {
          throw connectorError('invalid_input', '请明确确认启用单聊自动回复。');
        }
      }
      if (!previous) {
        db.prepare(`INSERT INTO connector_bots
          (label,credentialRef,appId,tenantKey,botOpenId,directAllowlist,groupAllowlist,enabled,id,replyMode) VALUES(?,?,?,?,?,?,?,?,?,?)`)
          .run(...fields, Number(input.enabled === true), id, mode);
      } else {
        if (previous.appId !== input.appId || previous.tenantKey !== input.tenantKey || previous.botOpenId !== input.botOpenId) {
          throw connectorError('invalid_input', '更换飞书应用、租户或机器人身份时请新建配置。');
        }
        db.prepare(`UPDATE connector_bots SET label=?,credentialRef=?,appId=?,tenantKey=?,botOpenId=?,
          directAllowlist=?,groupAllowlist=?,enabled=?,replyMode=?,revision=revision+1 WHERE id=?`)
          .run(...fields, Number(input.enabled ?? Boolean(previous.enabled)), mode, id);
      }
      const { revision, ...record } = bot(id);
      return publicBot(record);
    });
  }

  function removeBot({ id }) {
    bot(id);
    db.prepare('DELETE FROM connector_bots WHERE id=?').run(id);
    return { id, removed: true };
  }

  function listInbox({ botId, conversationId, limit = 50 }) {
    bot(botId);
    if (conversationId !== undefined && !externalId(conversationId, requiredId) ||
        !Number.isInteger(limit) || limit < 1 || limit > 200) invalid();
    return db.prepare(`SELECT i.id,i.botId,i.conversationId,c.conversationKey,i.messageId,i.senderId,i.text,i.receivedAt
      FROM connector_inbox i JOIN connector_conversations c ON i.conversationId=c.id
      WHERE i.botId=? AND (? IS NULL OR i.conversationId=?) ORDER BY i.receivedAt DESC, i.rowid DESC LIMIT ?`)
      .all(botId, conversationId ?? null, conversationId ?? null, limit)
      .map(row => ({ ...row, platform: 'feishu', trust: 'external', canExecuteCommands: false }));
  }

  function insertMessage(botId, revision, message) {
    return transaction(() => {
      const current = db.prepare('SELECT enabled, revision, replyMode FROM connector_bots WHERE id=?').get(botId);
      if (!current?.enabled || current.revision !== revision) return { status: 'disabled' };
      if (db.prepare('SELECT 1 FROM connector_inbox WHERE botId=? AND (eventId=? OR messageId=?)')
        .get(botId, message.eventId, message.messageId)) return { status: 'duplicate' };
      db.prepare('INSERT INTO connector_conversations VALUES(?,?,?) ON CONFLICT(botId,conversationKey) DO NOTHING')
        .run(randomUUID(), botId, message.conversationKey);
      const conversation = db.prepare('SELECT id FROM connector_conversations WHERE botId=? AND conversationKey=?')
        .get(botId, message.conversationKey);
      const id = randomUUID();
      db.prepare(`INSERT INTO connector_inbox (id,botId,conversationId,eventId,messageId,senderId,text,receivedAt)
        VALUES(?,?,?,?,?,?,?,?)`).run(id, botId, conversation.id, message.eventId, message.messageId, message.senderId,
        message.text, new Date(now()).toISOString());
      if (current.replyMode !== 'inbox') im.queue({botId, id, revision, auto: current.replyMode === 'auto' && message.conversationKey.startsWith('c2c:')});
      return { status: 'accepted', id, conversationId: conversation.id };
    });
  }

  async function receiveFeishu(botId, raw) {
    const chosen = bot(botId);
    if (!chosen.enabled) return { status: 'disabled' };
    const credential = await secret('feishu-im', chosen.credentialRef);
    if (closed) return { status: 'disabled' };
    const current = db.prepare('SELECT enabled,revision FROM connector_bots WHERE id=?').get(botId);
    if (!current?.enabled || chosen.revision !== current.revision) return { status: 'disabled' };
    const result = verifyFeishuEvent(raw, credential?.verificationToken);
    if (result.challenge) return { challenge: result.challenge };
    const message = normalizeFeishuMessage(result.payload, publicBot(chosen));
    return message ? insertMessage(botId, chosen.revision, message) : { status: 'ignored' };
  }

  const actions = new Map([
    ['connector.list', connectorList],
    ['connector.account.save', saveAccount],
    ['connector.account.remove', removeAccount],
    ['connector.method.set', setGrant],
    ['connector.invoke', invoke],
    ['im.bot.list', listBots],
    ['im.bot.save', saveBot],
    ['im.bot.remove', removeBot],
    ['im.inbox.list', listInbox],
    ['im.reply.list', im.list],
    ['im.reply.preview', im.preview],
    ['im.reply.confirm', im.confirm],
    ['im.health', im.health],
    ['im.binding.start', imBinding.start],
    ['im.binding.status', imBinding.status],
    ['im.binding.cancel', imBinding.cancel],
    ['im.binding.disconnect', imBinding.disconnect],
    ['im.binding.verify', imBinding.verify],
    ['im.binding.list', imBinding.list],
    ['im.bind.start', imBinding.start],
    ['im.bind.status', imBinding.status],
    ['im.bind.cancel', imBinding.cancel],
    ['im.bind.disconnect', imBinding.disconnect],
    ['im.bind.list', imBinding.list],
    ...['preview', 'commit', 'status', 'revoke'].map(name => {
      const action = 'connector.write.' + name;
      return [action, input => writes.dispatch(action, input)];
    }),
  ]);

  return {
    async dispatch(action, input = {}) {
      if (closed) throw connectorError('closed', '连接器已关闭。');
      if (!input || typeof input !== 'object' || Array.isArray(input)) invalid();
      if (typeof action === 'string' && action.startsWith('mcp.')) return mcp.dispatch(action, input);
      const call = actions.get(action);
      if (!call) throw connectorError('unsupported_action', '此连接器操作不可用。');
      return call(input);
    },
    receiveFeishu,
    drainIm: im.drain,
    drainImProviders: () => Promise.allSettled(Object.values(localProviders).map(provider => provider.drain?.()).filter(Boolean)),
    invalidateImProviders: () => Object.values(localProviders).forEach(provider => provider.invalidate?.()),
    drainWechat: () => Promise.allSettled(Object.values(localProviders).map(provider => provider.drain?.()).filter(Boolean)),
    invalidateWechat: () => Object.values(localProviders).forEach(provider => provider.invalidate?.()),
    close() {
      if (closed) return closing;
      closed = true;
      reader.close();
      const work = [im.stop(), writes.drain(), mcp.drain(), ...Object.values(localProviders).map(provider => provider.close?.())].filter(Boolean);
      if (work.length) {
        closing = Promise.allSettled(work).then(() => db.close());
        return closing;
      }
      db.close();
    },
  };
}
