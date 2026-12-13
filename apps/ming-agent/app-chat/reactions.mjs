const categories = [
  ['手势', [['👍', '赞 同意 支持 认可'], ['👎', '踩 不赞同 反对'], ['👏', '鼓掌 棒'], ['🙌', '举手 欢呼'],
    ['🙏', '感谢 拜托 合十'], ['🤝', '握手 合作'], ['👋', '挥手 你好 再见'], ['💪', '加油 力量'],
    ['👌', '好的 没问题'], ['✌️', '胜利 剪刀手'], ['🫶', '比心 喜爱'], ['🤞', '祝好运']]],
  ['笑脸与心情', [['😀', '开心 笑脸'], ['😄', '高兴 笑'], ['😂', '笑哭 好笑'], ['🤣', '大笑 笑翻'],
    ['🙂', '微笑'], ['😉', '眨眼'], ['😊', '害羞 微笑'], ['🥰', '喜欢 爱心'], ['😍', '心动 喜欢'],
    ['😎', '酷 墨镜'], ['🤔', '思考 疑问'], ['🧐', '好奇 单片眼镜'], ['😮', '惊讶'],
    ['😅', '尴尬 汗'], ['😬', '紧张'], ['😐', '平静 无语'], ['🙄', '翻白眼'], ['😢', '难过 哭泣'],
    ['😭', '大哭'], ['😠', '生气'], ['😴', '困 睡觉'], ['🤯', '震惊']]],
  ['爱心与符号', [['❤️', '红心 爱 喜欢'], ['🧡', '橙心'], ['💚', '绿心'], ['💙', '蓝心'], ['💜', '紫心'],
    ['💛', '黄心'], ['🤍', '白心'], ['💔', '心碎'], ['✅', '对勾 确认 完成'], ['❌', '叉 错误'],
    ['❓', '问号 疑问'], ['❗', '感叹号 重要'], ['💯', '满分'], ['♻️', '循环 回收']]],
  ['庆祝与活动', [['🎉', '庆祝 派对'], ['🥳', '庆祝 生日'], ['🎊', '彩纸 欢庆'], ['✨', '闪亮 闪光'],
    ['🔥', '火 热门 太棒'], ['⭐', '星星 收藏'], ['🏆', '奖杯 冠军'], ['🎁', '礼物'], ['🎈', '气球'],
    ['🎯', '靶心 目标 命中'], ['🎵', '音乐'], ['🎮', '游戏']]],
  ['自然与动物', [['🐱', '小猫 猫咪'], ['🐶', '小狗'], ['🐼', '熊猫'], ['🦊', '狐狸'], ['🐢', '乌龟'],
    ['🌱', '幼苗 成长'], ['🌻', '向日葵'], ['🌈', '彩虹'], ['☀️', '太阳 晴天'], ['🌙', '月亮 晚安'],
    ['☁️', '云朵'], ['⚡', '闪电 迅速']]],
  ['物品与地点', [['💡', '灯泡 灵感 想法'], ['🔍', '放大镜 搜索'], ['📌', '图钉 标记'], ['📝', '笔记 记录'],
    ['📚', '书 学习'], ['💻', '电脑 代码'], ['🔧', '扳手 修复'], ['☕', '咖啡 休息'], ['🍵', '茶'],
    ['🍰', '蛋糕'], ['🚀', '火箭 发布 起飞'], ['🏠', '家 房屋']]],
];
const names = new Map(categories.flatMap(([, entries]) => entries));
const quick = ['👍', '❤️', '😂', '🎉', '🤔'];
const hues = new Map([['👍', 'green'], ['👎', 'red'], ['❤️', 'red'], ['🔥', 'orange'],
  ['😂', 'orange'], ['🎉', 'purple'], ['✨', 'purple'], ['🤔', 'blue'], ['💡', 'orange'], ['✅', 'green']]);
const writeQueues = new WeakMap();
const refreshSubscriptions = new WeakMap();
const burstLayers = new WeakMap();
let pickerCount = 0;

function enqueueWrite(api, messageId, write) {
  if (!writeQueues.has(api)) writeQueues.set(api, new Map());
  const queue = writeQueues.get(api);
  const next = (queue.get(messageId) ?? Promise.resolve()).then(write);
  const tail = next.catch(() => {});
  queue.set(messageId, tail);
  void tail.then(() => { if (queue.get(messageId) === tail) queue.delete(messageId); });
  return next;
}

function subscribeToRefresh(api, { sessionId, messageId }, update) {
  if (typeof api.onWorkspaceChanged !== 'function') return;
  let subscription = refreshSubscriptions.get(api);
  if (!subscription) {
    const messages = new Map();
    const unsubscribe = api.onWorkspaceChanged(detail => {
      for (const refresh of messages.get(detail?.messageId) ?? []) refresh(detail.sessionId);
    });
    subscription = { messages, unsubscribe };
    refreshSubscriptions.set(api, subscription);
  }
  const { messages, unsubscribe } = subscription;
  if (!messages.has(messageId)) messages.set(messageId, new Set());
  const listeners = messages.get(messageId);
  const refresh = changedSession => { if (changedSession === sessionId) void update(); };
  listeners.add(refresh);
  return () => {
    listeners.delete(refresh);
    if (!listeners.size) messages.delete(messageId);
    if (!messages.size && typeof unsubscribe === 'function') {
      unsubscribe();
      refreshSubscriptions.delete(api);
    }
  };
}

function burstLayer(document) {
  if (burstLayers.has(document)) return burstLayers.get(document);
  const window = document.defaultView;
  const motion = window.matchMedia('(prefers-reduced-motion: reduce)');
  const scenes = new Map();
  const layer = document.createElement('div');
  layer.className = 'ming-reaction-bursts';
  layer.setAttribute('aria-hidden', 'true');
  let frame = 0;

  function cancel(owner) {
    scenes.get(owner)?.node.remove();
    scenes.delete(owner);
    if (scenes.size) return;
    window.cancelAnimationFrame(frame);
    frame = 0;
    layer.remove();
    document.removeEventListener('visibilitychange', cancelWhenHidden);
    motion.removeEventListener('change', cancelWhenHidden);
  }

  function cancelWhenHidden() {
    if (document.hidden || motion.matches) for (const owner of scenes.keys()) cancel(owner);
  }

  function draw(now) {
    frame = 0;
    for (const [owner, scene] of scenes) {
      scene.started ??= now;
      if (!scene.anchor.isConnected || now - scene.started >= 620) {
        cancel(owner);
        continue;
      }
      const rect = scene.anchor.getBoundingClientRect();
      scene.node.style.left = `${rect.left + rect.width / 2}px`;
      scene.node.style.top = `${rect.top + rect.height / 2}px`;
      scene.node.hidden = false;
    }
    if (scenes.size) frame = window.requestAnimationFrame(draw);
  }

  function play(owner, anchor, emoji) {
    if (document.hidden || motion.matches || !anchor.isConnected) return;
    cancel(owner);
    anchor.animate?.([
      {transform: 'scale(.76)'}, {transform: 'scale(1.12)', offset: .58}, {transform: 'scale(1)'}
    ], {duration: 250, easing: 'ease-out'});
    if (scenes.size >= 4) cancel(scenes.keys().next().value);
    if (!scenes.size) {
      document.body.append(layer);
      document.addEventListener('visibilitychange', cancelWhenHidden);
      motion.addEventListener('change', cancelWhenHidden);
    }
    const node = document.createElement('div');
    node.className = 'ming-reaction-burst';
    node.dataset.hue = hues.get(emoji) ?? 'green';
    node.hidden = true;
    const center = document.createElement('span');
    center.textContent = emoji;
    node.append(center);
    for (let i = 0; i < 6; i++) {
      const particle = document.createElement('i');
      const angle = i * Math.PI / 3;
      const distance = i % 2 ? 26 : 39;
      particle.style.setProperty('--x', `${Math.cos(angle) * distance}px`);
      particle.style.setProperty('--y', `${Math.sin(angle) * distance}px`);
      node.append(particle);
    }
    layer.append(node);
    scenes.set(owner, { node, anchor });
    if (!frame) frame = window.requestAnimationFrame(draw);
  }

  const manager = { play, cancel };
  burstLayers.set(document, manager);
  return manager;
}

export function mountReactions(el, { sessionId, messageId, role, api }) {
  if (!['user', 'assistant'].includes(role)) return { update() {}, destroy() {} };
  const document = el.ownerDocument;
  const window = document.defaultView;
  const editable = role === 'assistant';
  const actor = editable ? 'user' : 'assistant';
  const reference = { sessionId, messageId };
  const lifetime = new window.AbortController();
  const owner = {};
  const effects = burstLayer(document);
  const pending = new Map();
  const badges = new Map();
  const toggles = new Map();
  let confirmed = new Set();
  let revision = -1;
  let destroyed = false;
  let errorTimer;

  const create = (tag, className, text) => {
    const node = document.createElement(tag);
    node.className = className;
    if (text) node.textContent = text;
    return node;
  };
  const button = (className, text, label = text) => {
    const node = create('button', className, text);
    node.type = 'button';
    node.setAttribute('aria-label', label);
    return node;
  };
  const on = (node, type, handle, options) => node.addEventListener(type, handle, { ...options, signal: lifetime.signal });
  const root = create('div', 'ming-reactions');
  const list = create('div', 'ming-reaction-badges');
  const status = create('span', 'ming-reaction-error');
  status.setAttribute('role', 'status');
  root.append(list, status);
  el.append(root);

  function displayed() {
    const result = new Set(confirmed);
    for (const { emoji, present } of pending.values()) {
      if (present) result.add(emoji);
      else result.delete(emoji);
    }
    return result;
  }

  function paint() {
    const selected = displayed();
    for (const [emoji, node] of badges) {
      if (selected.has(emoji)) continue;
      if (document.activeElement === node) more?.focus({ preventScroll: true });
      node.remove();
      badges.delete(emoji);
    }
    for (const emoji of selected) {
      if (badges.has(emoji)) continue;
      const name = names.get(emoji) ?? emoji;
      const node = editable ? button('ming-reaction-badge', emoji, `移除表情：${name}`) : create('span', 'ming-reaction-badge', emoji);
      node.dataset.hue = hues.get(emoji) ?? 'green';
      if (editable) {
        node.setAttribute('aria-pressed', 'true');
        node.onclick = () => change(emoji);
      } else {
        node.setAttribute('role', 'img');
        node.setAttribute('aria-label', `助手的表情回应：${name}`);
      }
      badges.set(emoji, node);
      list.append(node);
    }
    for (const [node, emoji] of toggles) node.setAttribute('aria-pressed', String(selected.has(emoji)));
  }

  function accept(snapshot) {
    if (!snapshot || !Number.isSafeInteger(snapshot.revision) || snapshot.revision < 0 || !Array.isArray(snapshot.reactions)) {
      throw new Error('Invalid reaction snapshot.');
    }
    if (destroyed || snapshot.revision <= revision) return;
    const next = new Set(snapshot.reactions.filter(item => item?.actor === actor && typeof item.emoji === 'string').map(item => item.emoji));
    const arrival = !editable && revision >= 0 ? [...next].filter(emoji => !confirmed.has(emoji)).at(-1) : undefined;
    confirmed = next;
    revision = snapshot.revision;
    paint();
    if (arrival) effects.play(owner, badges.get(arrival), arrival);
  }

  async function update() {
    if (destroyed) return;
    try { accept(await api.workspace('reaction.list', reference)); }
    catch { /* Keep the visible state until the next refresh. */ }
  }

  async function change(emoji) {
    if (destroyed) return;
    if (revision < 0) await update();
    if (destroyed || revision < 0) return;
    const operationId = window.crypto.randomUUID();
    const present = !displayed().has(emoji);
    const operation = { ...reference, emoji, present, operationId };
    pending.set(operationId, operation);
    status.textContent = '';
    paint();
    if (present) effects.play(owner, badges.get(emoji), emoji);
    else effects.cancel(owner);
    try {
      accept(await enqueueWrite(api, messageId, () => api.workspace('reaction.set', operation)));
    } catch {
      if (!destroyed) {
        if (present && displayed().has(emoji) && !confirmed.has(emoji)) effects.cancel(owner);
        status.textContent = '未能更新表情，请重试。';
        window.clearTimeout(errorTimer);
        errorTimer = window.setTimeout(() => { status.textContent = ''; }, 4500);
        void update();
      }
    } finally {
      pending.delete(operationId);
      if (!destroyed) paint();
    }
  }

  let more;
  let disposeControls;
  if (editable) {
    el.classList.add('ming-reaction-host');
    const bar = create('div', 'ming-reaction-bar');
    bar.setAttribute('role', 'group');
    bar.setAttribute('aria-label', '快捷表情回应');
    const panel = create('div', 'ming-reaction-picker');
    panel.id = `ming-reaction-picker-${++pickerCount}`;
    panel.setAttribute('popover', 'manual');
    panel.setAttribute('role', 'dialog');
    panel.setAttribute('aria-label', '选择表情回应');
    const search = create('input', 'ming-reaction-search');
    search.type = 'search';
    search.placeholder = '搜索表情';
    search.setAttribute('aria-label', '搜索表情');
    const navigation = create('div', 'ming-reaction-categories');
    navigation.setAttribute('role', 'group');
    navigation.setAttribute('aria-label', '表情分类');
    const grid = create('div', 'ming-reaction-results');
    const empty = create('p', 'ming-reaction-empty', '没有找到表情');
    empty.setAttribute('role', 'status');
    panel.append(search, navigation, grid, empty);
    let active = categories[0][0];
    let results = [];
    let opened = false;
    let opener;
    let pickerEvents;
    let positionFrame = 0;
    let holdTimer;
    let pointerStart;

    function emojiButton(emoji, pick) {
      const node = button('ming-reaction-choice', emoji, names.get(emoji) ?? emoji);
      node.title = names.get(emoji).split(' ')[0];
      node.setAttribute('aria-pressed', String(displayed().has(emoji)));
      toggles.set(node, emoji);
      node.onclick = () => {
        if (pick) closePicker(true);
        void change(emoji);
      };
      return node;
    }

    const categoryButtons = categories.map(([name]) => {
      const tab = button('ming-reaction-category', name);
      tab.onclick = () => {
        active = name;
        search.value = '';
        renderPicker();
      };
      navigation.append(tab);
      return tab;
    });

    function renderPicker() {
      const term = search.value.trim().toLocaleLowerCase();
      for (const node of results) toggles.delete(node);
      for (const node of categoryButtons) node.setAttribute('aria-pressed', String(!term && node.textContent === active));
      const groups = categories.filter(([name]) => term || name === active);
      results = groups.flatMap(([name, entries]) => entries.filter(([emoji, label]) =>
        !term || `${emoji} ${name} ${label}`.includes(term)).map(([emoji]) => emojiButton(emoji, true)));
      grid.replaceChildren(...results);
      results.forEach((node, index) => { node.tabIndex = index ? -1 : 0; });
      empty.hidden = results.length > 0;
    }

    function positionPicker() {
      const rect = opener.getBoundingClientRect();
      const padding = 8;
      const top = rect.bottom + panel.offsetHeight + padding <= window.innerHeight ? rect.bottom + 6 : rect.top - panel.offsetHeight - 6;
      panel.style.top = `${Math.max(padding, top)}px`;
      panel.style.left = `${Math.max(padding, Math.min(rect.right - panel.offsetWidth, window.innerWidth - panel.offsetWidth - padding))}px`;
    }

    function reposition() {
      if (!opened || positionFrame) return;
      positionFrame = window.requestAnimationFrame(() => { positionFrame = 0; if (opened) positionPicker(); });
    }

    function closePicker(focus = false) {
      if (!opened) return;
      opened = false;
      pickerEvents.abort();
      opener.setAttribute('aria-expanded', 'false');
      panel.hidePopover();
      if (focus) opener.focus({ preventScroll: true });
    }

    function openPicker(source) {
      opener = source;
      opened = true;
      pickerEvents = new window.AbortController();
      const { signal } = pickerEvents;
      opener.setAttribute('aria-expanded', 'true');
      search.value = '';
      renderPicker();
      panel.showPopover();
      positionPicker();
      search.focus({ preventScroll: true });
      document.addEventListener('pointerdown', event => {
        if (!panel.contains(event.target) && !opener.contains(event.target)) closePicker();
      }, { capture: true, signal });
      window.addEventListener('scroll', reposition, { capture: true, passive: true, signal });
      window.addEventListener('resize', reposition, { passive: true, signal });
    }

    function reveal() {
      bar.firstElementChild.focus({ preventScroll: true });
    }

    function clearHold() {
      window.clearTimeout(holdTimer);
      pointerStart = undefined;
    }

    bar.append(...quick.map(emoji => emojiButton(emoji, false)));
    more = button('ming-reaction-more', '+', '更多表情');
    more.title = '更多表情';
    more.setAttribute('aria-haspopup', 'dialog');
    more.setAttribute('aria-controls', panel.id);
    more.setAttribute('aria-expanded', 'false');
    more.onclick = () => { if (opened) closePicker(true); else openPicker(more); };
    bar.append(more);
    const respond = button('text-button', '回应', '用表情回应铭荼');
    respond.setAttribute('aria-haspopup', 'dialog');
    respond.setAttribute('aria-controls', panel.id);
    respond.setAttribute('aria-expanded', 'false');
    respond.onclick = () => { if (opened) closePicker(true); else openPicker(respond); };
    root.append(respond, bar, panel);

    on(search, 'input', () => { renderPicker(); reposition(); });
    on(panel, 'keydown', event => {
      const index = results.indexOf(document.activeElement);
      const offset = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -6, ArrowDown: 6 }[event.key];
      let target;
      if (event.target === search && event.key === 'ArrowDown') target = 0;
      else if (index >= 0 && Number.isInteger(offset)) target = Math.min(results.length - 1, Math.max(0, index + offset));
      else if (index >= 0 && event.key === 'Home') target = 0;
      else if (index >= 0 && event.key === 'End') target = results.length - 1;
      if (!results[target]) return;
      event.preventDefault();
      for (const node of results) node.tabIndex = node === results[target] ? 0 : -1;
      results[target].focus();
    });
    queueMicrotask(() => {
      if (destroyed) return;
      const surface = el.closest('.message') ?? el;
      on(surface, 'contextmenu', event => {
        if (panel.contains(event.target) || window.getSelection()?.toString()) return;
        event.preventDefault();
        reveal();
      });
      on(surface, 'pointerdown', event => {
        if (!['touch', 'pen'].includes(event.pointerType) || event.target.closest('button, a, input, textarea')) return;
        clearHold();
        pointerStart = event;
        holdTimer = window.setTimeout(reveal, 500);
      });
      on(surface, 'pointermove', event => {
        if (pointerStart && Math.hypot(event.clientX - pointerStart.clientX, event.clientY - pointerStart.clientY) > 10) clearHold();
      });
      for (const type of ['pointerup', 'pointercancel', 'pointerleave']) on(surface, type, clearHold);
      on(surface, 'keydown', event => {
        if (event.key !== 'Escape' || (!opened && !bar.contains(document.activeElement))) return;
        event.preventDefault();
        event.stopPropagation();
        if (opened) closePicker(true);
        else if (surface.tabIndex === -1) surface.focus({ preventScroll: true });
        else document.activeElement.blur();
      });
      on(surface, 'focusout', event => {
        if (!event.relatedTarget || !surface.contains(event.relatedTarget)) closePicker();
      });
    });
    disposeControls = () => {
      clearHold();
      closePicker();
      window.cancelAnimationFrame(positionFrame);
      el.classList.remove('ming-reaction-host');
    };
  }

  const unsubscribe = subscribeToRefresh(api, reference, update);
  void update();
  return {
    update,
    destroy() {
      if (destroyed) return;
      destroyed = true;
      lifetime.abort();
      unsubscribe?.();
      window.clearTimeout(errorTimer);
      disposeControls?.();
      effects.cancel(owner);
      root.remove();
    },
  };
}
