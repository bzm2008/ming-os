import { element, button } from './dom.mjs';

const labels = {files:'智能搜索 · 查找文件', search:'听岚音乐 · 查找本地歌曲',
  playlist:'听岚音乐 · 整理歌单', docx:'Papyrus · 网页整理'};
const phases = {review:'待核对', busy:'处理中', committing:'正在执行', saved:'已另存', sent:'已交接'};

export function mountWorkflow(api) {
  const get = id => document.getElementById('workflow-' + id);
  const trigger = get('trigger');
  const dialog = get('dialog');
  const status = get('status');
  const form = get('form');
  const {action, query, name} = form.elements;
  const items = get('items');
  const scroll = get('scroll');
  const paging = get('paging');
  const more = get('more');

  function updatePaging() {
    // Test against the full body space including the pager's own row, so
    // shrinking content cannot leave behind a self-sustaining scrollbar.
    const available = scroll.clientHeight + paging.offsetHeight;
    paging.hidden = !dialog.open || scroll.scrollHeight <= available + 1;
    const atEnd = scroll.scrollTop + scroll.clientHeight >= scroll.scrollHeight - 2;
    more.textContent = atEnd ? '返回顶部 ↑' : '继续向下 ↓';
  }
  const observer = new ResizeObserver(updatePaging);
  observer.observe(scroll);
  observer.observe(get('content'));
  scroll.addEventListener('scroll', updatePaging, {passive:true});
  more.addEventListener('click', () => {
    const last = scroll.scrollTop + scroll.clientHeight >= scroll.scrollHeight - 2;
    scroll.scrollTop = last ? 0 : scroll.scrollTop + Math.max(1, scroll.clientHeight - 48);
    updatePaging();
  });
  scroll.addEventListener('focusin', event => {
    const control = event.target;
    if (control === scroll) return;
    const bounds = scroll.getBoundingClientRect();
    const group = control.closest('.workflow-actions, #workflow-form');
    const target = group && group.getBoundingClientRect().height <= bounds.height - 24 ? group : control;
    const rect = target.getBoundingClientRect();
    if (rect.top < bounds.top + 8 || rect.bottom > bounds.bottom - 8) {
      target.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'});
    }
  });
  let generation = 0;
  let expiry;
  function reveal() {
    if (!dialog.open && !document.querySelector('dialog[open]')) {
      dialog.showModal();
      updatePaging();
    }
  }
  function render(tasks) {
    clearTimeout(expiry);
    const focus = document.activeElement?.dataset?.workflow;
    const busy = tasks.some(t => ['busy','committing'].includes(t.phase));
    items.replaceChildren();
    for (const task of [...tasks].reverse()) {
      const {phase, plan, type, id} = task;
      const card = element('article','workflow-card');
      const heading = element('h3',null,labels[type]);
      heading.append(element('span',null,phases[phase]));
      card.append(heading);
      if (type === 'docx') {
        card.append(element('strong',null,plan.title));
        for (const block of plan.data.blocks) {
          card.append(element(block.style === 'heading' ? 'h4' : 'p','workflow-text',block.text));
        }
        if (task.filename) card.append(element('strong',null,task.filename));
      } else {
        card.append(element('p','workflow-text',plan.query));
        if (plan.name) card.append(element('p','workflow-text','歌单名称 · ' + plan.name));
        card.append(element('small', null, type === 'files' ?
          '交给系统智能搜索，不在这里读取文件。' : '仅预览已授权的本地曲库。创建和撤销请在听岚中确认。'));
      }
      card.append(element('p','workflow-state',task.note));
      const actions = element('div','workflow-actions');
      function add(action, label, primary = false) {
        const control = button('dialog-action' + (primary ? ' primary' : ''), label, () =>
          void invoke('run',{id,action}));
        control.dataset.workflow = id + '-' + action;
        control.disabled = action === 'cancel' ? phase === 'committing' : busy;
        actions.append(control);
      }
      if (type === 'docx') {
        if (phase === 'saved') {
          add('open','用 Papyrus 编辑',true);
          add('undo','撤销另存…');
        } else if (phase === 'review') {
          add('save','选择位置并另存…',true);
          if (task.provider === 'cloud') add('offline','恢复本机提取');
          else add('cloud','用 Scallion 联网整理…');
        }
      } else if (!busy) {
        add('launch', type === 'files' ? '打开智能搜索' : '交给听岚预览',true);
      }
      add('cancel',phase === 'busy' ? '取消等待' : ['sent','saved'].includes(phase) ? '移除记录' : '取消任务');
      card.append(actions);
      items.append(card);
    }
    updatePaging();
    if (focus) {
      const restored = [...items.querySelectorAll('button')].find(node => node.dataset.workflow === focus && !node.disabled);
      (restored ?? scroll).focus({preventScroll:true});
    }
    trigger.dataset.pending = tasks.length ? 'yes' : 'no';
    if (tasks.length) expiry = setTimeout(() => void invoke('snapshot'), 60000);
  }
  async function invoke(action, payload, show = false) {
    const generationAtStart = ++generation;
    try {
      const result = await api.localWorkflow(action, payload);
      if (result?.unsupported || generationAtStart !== generation) return;
      trigger.hidden = false;
      status.textContent = result.error || (result.rejected ?
        '无法接收摘录。请检查来源或移除旧任务后重试。' : '');
      render(result.tasks);
      if (show && (result.tasks.length || result.rejected)) reveal();
      if (action === 'prepare' && !result.error) query.value = name.value = '';
    } catch {
      status.textContent = '本机服务暂时不可用，请重新打开任务。';
    }
  }
  api.onLocalWorkflow(event => void invoke('snapshot',undefined,Boolean(event?.initial || event?.rejected)));
  trigger.addEventListener('click', () => {reveal(); void invoke('snapshot');});
  get('close').addEventListener('click', () => dialog.close());
  action.addEventListener('change', () => {
    const playlist = action.value === 'playlist';
    get('name').hidden = !playlist;
    name.required = playlist;
    query.placeholder = action.value === 'files' ? '找上周报告的文件' :
      playlist ? '最近播放' : '帮我找旅人的歌';
  });
  form.addEventListener('submit', event => {
    event.preventDefault();
    void invoke('prepare', {action:action.value, query:query.value, name:name.value});
  });
  void invoke('snapshot', undefined, true);
}
