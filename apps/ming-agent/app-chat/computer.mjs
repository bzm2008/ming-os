import {randomUUID} from 'node:crypto';
import {isIP} from 'node:net';

function webAddress(raw) {
  const url = typeof raw === 'string' && raw.length <= 1200 && URL.parse(raw);
  if (!url || url.protocol !== 'https:' || url.port || url.username || url.password || isIP(url.hostname) ||
      !/^[a-z0-9.-]+\.[a-z]{2,}$/i.test(url.hostname) || /\.(local|localhost|internal|lan|home|onion)$/i.test(url.hostname)) {
    throw new Error('请提供公开网站的 HTTPS 地址。');
  }
  return url.href;
}

function clean(text) {
  return text.replace(/[\p{Cc}\p{Cf}]/gu, ' ');
}

export function createComputer(electron, owner, signal, drivers = {}) {
  signal.throwIfAborted();
  if (!owner || owner.isDestroyed()) throw new Error('请先打开铭荼桌面窗口。');
  let surface;
  let target;
  let idle;
  let count = 0;
  let busy = false;
  let stopped = false;
  const lifetime = new AbortController();
  const controls = new Map();
  function release() {
    clearTimeout(idle);
    controls.clear();
    surface?.close();
    surface = undefined;
  }
  function close() {
    stopped = true;
    lifetime.abort();
    owner.removeListener('closed', close);
    signal.removeEventListener('abort', close);
    release();
  }
  owner.once('closed', close);
  signal.addEventListener('abort', close, {once:true});

  async function approve(action, detail, report) {
    const summary = clean(`${action} · ${target}`).slice(0, 120);
    report('waiting', summary);
    const timeout = AbortSignal.timeout(90_000);
    const cancel = AbortSignal.any([timeout, lifetime.signal]);
    let allowed = false;
    try {
      const result = await electron.dialog.showMessageBox(owner, {
        type: 'question', title: '铭荼 · 电脑操作', message: clean(action),
        detail: `${clean(target)}\n\n${detail}`, buttons: ['拒绝', '允许本次'], defaultId: 0, cancelId: 0,
        signal: cancel, noLink: true,
      });
      allowed = result.response === 1 && !cancel.aborted;
    } finally {
      report(allowed ? 'allowed' : timeout.aborted ? 'timeout' : 'denied', summary);
      if (!allowed) close();
    }
    if (!allowed) throw new Error(timeout.aborted ? '电脑操作确认超时。' : '用户已拒绝或取消电脑操作。');
  }

  async function execute(input, report) {
    if (stopped || ++count > 40) {
      close();
      throw new Error('本轮电脑操作已结束。');
    }
    const {action, app, url, ref, text, direction} = input;
    if (action === 'close') {
      release();
      return {closed:true};
    }
    if (action === 'open_web' || action === 'open_app') {
      const web = action === 'open_web';
      if (!web && (typeof app !== 'string' || !app.trim() || app.length > 100 || clean(app) !== app)) {
        throw new Error('请指定已打开的应用名。');
      }
      release();
      target = web ? webAddress(url) : app.trim();
      await approve(web ? '打开独立网页并读取内容？' : '读取此应用的当前窗口？',
        '本轮中，界面文字和控件会交给对话模型处理并保存在历史中。点击和填写会单独确认。', report);
      const open = web ? drivers.web ?? (await import('./computer-web.mjs')).openWeb
        : drivers.native ?? (await import('./computer-native.mjs')).openNative;
      lifetime.signal.throwIfAborted();
      surface = open(target, lifetime.signal, electron);
    } else if (!surface) {
      throw new Error('请先打开操作目标，空闲两分钟后需重新授权。');
    }
    const command = {action: 'inspect'};
    if (action === 'fill' || action === 'click') {
      const item = controls.get(ref);
      if (!item || item.action !== action) throw new Error('控件已失效或操作类型不匹配，请重新 inspect。');
      if (action === 'fill' && (typeof text !== 'string' || text.length > 1000 || clean(text) !== text)) {
        throw new Error('请输入 1000 字以内的单行普通文字。');
      }
      clearTimeout(idle);
      const destination = item.destination ? `\n目标：${clean(item.destination).slice(0, 1200)}` : '';
      const detail = `窗口：${clean(surface.title)}\n控件：${clean(item.label)}${destination}${action === 'fill' ? `\n填写：${text}` : ''}`;
      await approve(action === 'fill' ? '填写这个输入框？' : '点击这个控件？', detail, report);
      Object.assign(command, {action, item, text: action === 'fill' ? text : undefined});
    } else if (action === 'scroll' && ['up','down'].includes(direction)) {
      Object.assign(command, {action, direction});
    } else if (!['open_web','open_app','inspect'].includes(action)) {
      throw new Error('不支持此操作。');
    }
    clearTimeout(idle);
    controls.clear();
    lifetime.signal.throwIfAborted();
    const current = surface;
    const timeout = AbortSignal.timeout(20_000);
    const cancel = AbortSignal.any([timeout, lifetime.signal]);
    const abort = () => current.close();
    cancel.addEventListener('abort', abort, {once:true});
    try {
      const result = await current.run(command, cancel);
      cancel.throwIfAborted();
      current.title = result.title.slice(0, 160);
      const prefix = randomUUID().slice(0, 8);
      const items = result.controls.filter(item => item.action !== 'fill' ||
        !/password|passcode|secret|one.time|cvv|验证码|密码|银行卡/i.test(item.label)).slice(0, 80).map((item, index) => {
        const ref = `${prefix}-${index}`;
        controls.set(ref, item);
        return {ref, action:item.action, label:item.label, role:item.role, checked:item.checked};
      });
      idle = setTimeout(release, 120_000);
      idle.unref();
      return {title:current.title, text:result.text.slice(0, 6000), controls:items, truncated:result.truncated};
    } catch (error) {
      release();
      if (cancel.aborted) throw new Error('电脑操作已停止或超时，结果待核对，请勿重复提交。');
      throw error;
    } finally {
      cancel.removeEventListener('abort', abort);
    }
  }
  return {close, async execute(input, report) {
    if (busy) throw new Error('上一项操作仍在执行。');
    busy = true;
    try { return await execute(input, report); }
    finally { busy = false; }
  }};
}
