const labels = {
  idle: '可以开始',
  thinking: '正在思考',
  working: '正在处理',
  waiting: '等待确认',
  completed: '已完成',
  failed: '处理失败',
  acknowledged: '已收到回复',
  offline: '连接中断',
};
const taskPresentations = [
  { kind: 'organize', match: /resource|library|archive|organize|collection|资源|归档|整理|收藏/u, prop: '', action: '正在整理资源' },
  { kind: 'document', match: /pdf|word|excel|ppt|spreadsheet|presentation|document|docx|xlsx|pptx|文档|表格|幻灯片/u, prop: '', action: '正在编写文档' },
  { kind: 'image', match: /image|imagegen|illustrat|draw|paint|图像|图片|绘图|画/u, prop: '🎨', action: '正在画画' },
  { kind: 'video', match: /video|movie|clip|record|拍摄|视频|影片/u, prop: '📷', action: '正在拍摄' },
  { kind: 'notification', match: /notify|notification|message|send|reply|消息|通知|发送|回复/u, prop: '✉️', action: '正在处理消息' },
  { kind: 'research', match: /search|browse|fetch|research|搜索|浏览|检索/u, prop: '🔎', action: '正在查找资料' },
  { kind: 'code', match: /code|app|file|shell|terminal|ming_create|edit_app|代码|应用|文件/u, prop: '🛠️', action: '正在制作' },
];
const stylesheet = new URL('./pet.css', import.meta.url).href;
let nextPetId = 0;

export function mountPet(el, { state = 'idle', onLocate, onOpenInspector } = {}) {
  const document = el.ownerDocument;
  const view = document.defaultView;
  if (document.head && ![...document.querySelectorAll('link[rel="stylesheet"]')].some(link => link.href === stylesheet)) {
    const link = document.createElement('link');
    link.rel = 'stylesheet';
    link.href = stylesheet;
    document.head.append(link);
  }

  const create = (tag, part, text) => {
    const element = document.createElement(tag);
    element.className = 'ming-pet__' + part;
    if (text) element.textContent = text;
    if (tag === 'button') element.type = 'button';
    return element;
  };
  const root = document.createElement('section');
  root.className = 'ming-pet';
  root.setAttribute('aria-label', '铭荼伙伴');
  root.setAttribute('data-compact', 'false');
  root.dataset.compact = 'false';
  const header = create('div', 'header');
  const heading = create('div', 'heading');
  const name = create('strong', 'name', '铭荼');
  const status = create('span', 'status');
  status.setAttribute('role', 'status');
  status.setAttribute('aria-atomic', 'true');
  heading.append(name, status);
  const collapse = create('button', 'collapse');
  const art = create('button', 'art');
  art.setAttribute('aria-label', '点击铭荼定位当前任务');
  art.title = '定位当前任务';
  art.id = 'ming-pet-art-' + ++nextPetId;
  collapse.setAttribute('aria-controls', art.id);
  header.append(heading, collapse);
  const image = create('img', 'image');
  image.alt = '';
  image.width = 240;
  image.height = 240;
  image.decoding = 'async';
  const penguin = create('span', 'penguin');
  penguin.setAttribute('aria-hidden', 'true');
  penguin.append(create('span', 'penguin-face'), create('span', 'penguin-belly'));
  const prop = create('span', 'prop');
  prop.setAttribute('aria-hidden', 'true');
  const still = create('button', 'static', '静态模式');
  const locate = create('button', 'locate', '定位当前任务');
  const actions = create('div', 'actions');
  actions.append(still, locate);
  art.append(image, penguin, prop);
  root.append(header, art, actions);
  const previousAriaHidden = el.getAttribute('aria-hidden');
  el.removeAttribute('aria-hidden');
  el.append(root);

  const reducedMotion = view?.matchMedia?.('(prefers-reduced-motion: reduce)');
  let presented = !view?.IntersectionObserver;
  let collapsed = false;
  let staticMode = false;
  let current = {};
  let destroyed = false;

  function refreshMotion() {
    const moving = presented && !document.hidden && !collapsed && !staticMode &&
      !current.static && !reducedMotion?.matches;
    root.dataset.motion = moving ? 'on' : 'off';
    const action = current.action || 'idle';
    const suffix = moving ? '.gif' : '-still.png';
    const src = new URL('./assets/ming-tea-' + action + suffix, import.meta.url).href;
    if (image.src !== src) image.src = src;
  }

  function update(next) {
    if (destroyed) return;
    const value = typeof next === 'string' ? { phase: next } : next ?? {};
    const rawPhase = value.phase ?? value.status ?? value.state;
    const phase = rawPhase === 'running' ? 'working' : Object.hasOwn(labels, rawPhase) ? rawPhase : 'idle';
    const toolName = String(value.toolName || value.title || '').toLowerCase();
    const taskKind = value.taskKind ?? taskPresentations.find(item => item.match.test(toolName))?.kind ?? '';
    const presentation = taskPresentations.find(item => item.kind === taskKind);
    const animation = ['thinking', 'working'].includes(phase) && ['image', 'video', 'research', 'organize', 'document'].includes(taskKind)
      ? taskKind : phase;
    current = { phase, taskId: value.taskId, taskKind, action: animation, static: value.static === true };
    if (root.dataset.state !== phase) {
      root.dataset.state = phase;
      penguin.hidden = true;
    }
    root.dataset.task = taskKind || 'general';
    root.dataset.mood = phase;
    const action = presentation && ['thinking', 'working'].includes(phase) ? ' · ' + presentation.action : '';
    status.textContent = (value.statusText || labels[phase]) + action;
    prop.textContent = presentation && ['thinking', 'working'].includes(phase) ? presentation.prop : '';
    prop.hidden = !prop.textContent;
    locate.hidden = !current.taskId;
    art.disabled = !current.taskId && root.dataset.compact !== 'true';
    refreshMotion();
  }

  function renderControls() {
    art.hidden = collapsed && root.dataset.compact !== 'true';
    still.hidden = collapsed;
    collapse.setAttribute('aria-expanded', String(!collapsed));
    const label = collapsed ? '展开铭荼伙伴' : '收起铭荼伙伴';
    collapse.setAttribute('aria-label', label);
    collapse.title = label;
    still.setAttribute('aria-pressed', String(staticMode));
    refreshMotion();
  }

  function toggleCollapse() {
    collapsed = !collapsed;
    renderControls();
  }

  function toggleStatic() {
    staticMode = !staticMode;
    renderControls();
  }

  function locateTask() {
    if (root.dataset.compact === 'true' && onOpenInspector) {
      onOpenInspector();
      return;
    }
    if (!current.taskId) return;
    const detail = { taskId: current.taskId, state: current.phase };
    if (current.taskKind) detail.taskKind = current.taskKind;
    if (onLocate) onLocate(detail);
    else el.dispatchEvent(new view.CustomEvent('pet-locate', { bubbles: true, detail }));
  }

  const observer = view?.IntersectionObserver && new view.IntersectionObserver(entries => {
    presented = entries.at(-1).isIntersecting;
    refreshMotion();
  });
  observer?.observe(root);
  document.addEventListener('visibilitychange', refreshMotion);
  reducedMotion?.addEventListener('change', refreshMotion);
  collapse.addEventListener('click', toggleCollapse);
  still.addEventListener('click', toggleStatic);
  locate.addEventListener('click', locateTask);
  art.addEventListener('click', locateTask);
  update(state);
  renderControls();

  function moveTo(container, { compact = false } = {}) {
    if (destroyed || !container || typeof container.append !== 'function') return;
    container.append(root);
    root.setAttribute('data-compact', String(compact));
    root.dataset.compact = String(compact);
    art.disabled = !current.taskId && !compact;
    root.setAttribute('aria-label', compact ? '打开伙伴与执行动态' : '铭荼伙伴');
    art.setAttribute('aria-label', compact ? '打开伙伴与执行动态' : '点击铭荼定位当前任务');
    art.title = compact ? '打开伙伴与执行动态' : '定位当前任务';
    refreshMotion();
  }

  return {
    update,
    moveTo,
    destroy() {
      if (destroyed) return;
      destroyed = true;
      observer?.disconnect();
      document.removeEventListener('visibilitychange', refreshMotion);
      reducedMotion?.removeEventListener('change', refreshMotion);
      collapse.removeEventListener('click', toggleCollapse);
      still.removeEventListener('click', toggleStatic);
      locate.removeEventListener('click', locateTask);
      art.removeEventListener('click', locateTask);
      root.remove();
      if (previousAriaHidden != null) el.setAttribute('aria-hidden', previousAriaHidden);
    },
  };
}
