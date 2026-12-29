import { element, putText, button, messageOf, setNotice } from './dom.mjs';
import { memoryBudgetText, currentTimeText, modelOptionPresentation } from './workspace-view.mjs';
import { catalogView } from './catalog-view.mjs';

const credentialPattern = '[A-Za-z][A-Za-z0-9_\\-]{0,63}';
const budgetPresets = [[0, '不带入'], [1200, '少量'], [2400, '标准'], [4800, '较多'], [8000, '最多']];
const replyModes = [['inbox', '只收件'], ['draft', '生成草稿'], ['auto', '授权私聊自动回复']];
const replyStates = {
  queued: '等待生成', generating: '正在生成', draft: '待确认', send_queued: '等待发送',
  sending: '正在发送', sent: '已送达', revoked: '授权已撤销', failed: '失败',
  generation_unknown: '生成结果未确认', delivery_unknown: '送达结果未确认',
};
const operationStates = {
  pending: '待确认', in_progress: '正在处理', succeeded: '已完成', failed: '失败',
  unknown: '结果未确认，请到服务端核对', expired: '预览已过期', revoked: '已撤销',
};
const riskLabels = { low: '低风险', medium: '中风险', high: '高风险' };
const tabs = [['models', '模型与思考'], ['memory', '记忆'], ['connections', '连接与账户'], ['im', 'IM 助手'], ['updates', '检查更新']];

function field(label, control, hint) {
  const node = element('label', 'settings-field');
  node.append(element('span', 'settings-label', label), control);
  if (hint) node.append(element('small', 'settings-hint', hint));
  return node;
}

function input(name, { value = '', placeholder = '', pattern, required = false, type = 'text', maxLength = 200 } = {}) {
  const node = element('input');
  node.name = name;
  node.type = type;
  node.value = value;
  node.placeholder = placeholder;
  node.required = required;
  node.autocomplete = 'off';
  node.spellcheck = false;
  if (type === 'text') node.maxLength = maxLength;
  if (pattern) node.pattern = pattern;
  return node;
}

function selectInput(name, entries, value) {
  const control = element('select');
  control.name = name;
  for (const [key, label] of entries) {
    const option = element('option', '', label);
    option.value = key;
    control.append(option);
  }
  if (value !== undefined) control.value = value;
  return control;
}

function submitButton(label) {
  const control = element('button', 'dialog-action', label);
  control.type = 'submit';
  return control;
}

function toggle(label, checked, onChange) {
  const node = element('label', 'settings-switch');
  const box = element('input');
  box.type = 'checkbox';
  box.setAttribute('role', 'switch');
  box.checked = checked;
  if (onChange) box.addEventListener('change', () => onChange(box.checked, box));
  node.append(box, element('span', 'switch-track'), element('span', '', label));
  return node;
}

function confirmButton(text, confirmText, action) {
  let timer;
  const node = button('text-button danger', text, () => {
    if (!node.hasAttribute('data-armed')) {
      node.toggleAttribute('data-armed', true);
      putText(node, confirmText);
      timer = setTimeout(reset, 4000);
      return;
    }
    reset();
    void action(node);
  });
  function reset() {
    clearTimeout(timer);
    node.removeAttribute('data-armed');
    putText(node, text);
  }
  return node;
}

function command(text) {
  const node = element('pre', 'settings-command');
  node.append(element('code', '', text));
  return node;
}

function section(title, description) {
  const node = element('section', 'settings-section');
  node.append(element('h3', '', title));
  if (description) node.append(element('p', 'settings-description', description));
  return node;
}

function lines(value) {
  return value.split(/[\s,，]+/u).map(item => item.trim()).filter(Boolean);
}

export function mountSettings({ api, getAccount, getSessionId, openAccount, useExternalText }) {
  const dialog = document.getElementById('settings-dialog');
  const panel = document.getElementById('settings-panel');
  const status = document.getElementById('settings-status');
  const tabButtons = [...dialog.querySelectorAll('[data-settings-tab]')];
  let tab = 'memory';
  let generation = 0;
  let memoryQuery = '';
  let memoryTimer;
  const openInbox = new Set();
  let selectedConnector = null;
  let mcpExpanded = false;
  let linkTimer;
  const imTimers = new Map();

  const notify = (text, error = false) => setNotice(status, text, error);
  async function run(control, work, success) {
    if (control) control.disabled = true;
    try {
      const result = await work();
      if (success) notify(success);
      return result ?? true;
    } catch (error) {
      notify(messageOf(error), true);
      return false;
    } finally {
      if (control?.isConnected) control.disabled = false;
    }
  }

  function selectTab(key, focus = false) {
    tab = tabs.some(([value]) => value === key) ? key : 'memory';
    for (const control of tabButtons) {
      const selected = control.dataset.settingsTab === tab;
      control.setAttribute('aria-selected', String(selected));
      control.tabIndex = selected ? 0 : -1;
      if (selected && focus) control.focus();
    }
    void paint();
  }

  async function paint() {
    const ticket = ++generation;
    panel.setAttribute('aria-busy', 'true');
    let content;
    try {
      content = tab === 'models' ? await modelsPanel() : tab === 'memory' ? await memoryPanel() : tab === 'im' ? await imPanel() : tab === 'updates' ? await updatesPanel() : await connectionsPanel();
    } catch (error) {
      content = element('p', 'settings-empty', '无法读取设置。' + messageOf(error));
    }
    if (ticket !== generation || !dialog.open) return;
    const scroll = panel.scrollTop;
    panel.replaceChildren(content);
    panel.scrollTop = scroll;
    panel.removeAttribute('aria-busy');
  }

  for (const control of tabButtons) {
    control.addEventListener('click', () => { notify(); selectTab(control.dataset.settingsTab); });
    control.addEventListener('keydown', event => {
      if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp' && event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
      event.preventDefault();
      const index = tabButtons.indexOf(control);
      const step = event.key === 'ArrowDown' || event.key === 'ArrowRight' ? 1 : -1;
      selectTab(tabButtons[(index + step + tabButtons.length) % tabButtons.length].dataset.settingsTab, true);
    });
  }
  document.getElementById('settings-close').addEventListener('click', () => dialog.close());
  dialog.addEventListener('close', () => {
    generation++;
    clearTimeout(memoryTimer);
    clearTimeout(linkTimer);
    for (const timer of imTimers.values()) clearTimeout(timer);
    imTimers.clear();
  });

  async function modelsPanel() {
    const root = element('div', 'settings-page model-settings');
    const account = getAccount();
    const session = getSessionId();
    root.append(element('h3', '', '模型与思考'));
    if (!account?.loggedIn || !session) {
      root.append(element('p', 'settings-description', '登录 SCA 后即可为当前对话设置模型。'),
        button('dialog-action', '前往账户', () => { dialog.close(); openAccount(); }));
      return root;
    }
    const {policy} = await api.getModel(session);
    const mode = account.mode ?? account.plan?.key;
    const free = mode === 'free' || (!mode && account.models?.some(item => item.id === 'free') && !account.models.some(item => item.id === 'auto'));
    const managed = account.systemManaged === true;
    const models = [{id: 'auto', name: free ? 'Free（默认）' : 'Auto'},
      ...(managed ? [] : (account.models ?? []).filter(item => item.id !== 'auto'))];
    const description = managed ?
      (mode === 'payg' ? '当前账户只有按量余额。系统 AI 不会自动使用余额。' :
        '系统按服务器确认的资格选择模型。免费账户使用 Free，有效套餐使用 Auto。不自动扣按量余额。') :
      (free ? '主模型、子代理和孙代理默认使用 Free 模型集。可单独选择按量付费模型。' : 'Auto 优先用 DeepSeek 处理日常任务，复杂任务会增加思考。更改从下一条消息生效。');
    root.append(element('p', 'settings-description', description));
    const roles = [['main', '主模型', '按任务难度选择'], ['child', '子代理', '由主模型分派'], ['grandchild', '孙代理', '由子代理分派']];
    const strengths = [['auto', 'Auto'], ['low', '低'], ['medium', '中'], ['high', '高']];
    const fields = element('fieldset', 'model-fields');
    async function save(next, control) {
      fields.disabled = true;
      const saved = await run(null, () => api.setModel(session, next.main.model, next), '已保存，下条消息生效');
      fields.disabled = false;
      if (saved) Object.assign(policy, next);
      for (const select of fields.querySelectorAll('select')) {
        select.value = policy[select.dataset.role][select.dataset.key];
        const detail = select.closest('section').querySelector('small');
        if (select.dataset.key === 'model') detail.textContent = select.selectedOptions[0]?.dataset.price || '';
      }
      control.focus();
    }
    for (const [level, label, hint] of roles) {
      const row = element('section', 'model-setting');
      const title = element('div', 'model-heading');
      title.append(element('strong', '', label), element('span', 'settings-hint', hint));
      const model = element('select');
      const effort = element('select');
      for (const item of models) {
        const {name, subtitle, accessibleLabel} = modelOptionPresentation(item);
        const option = new Option(accessibleLabel, item.id);
        option.label = subtitle ? accessibleLabel : name;
        option.dataset.price = subtitle;
        option.disabled = item.available === false;
        model.add(option);
      }
      if (!models.some(item => item.id === policy[level].model)) {
        const option = new Option(policy[level].model + ' · 暂不可用', policy[level].model);
        option.disabled = true;
        model.add(option);
      }
      for (const [value, text] of strengths) effort.add(new Option(text, value));
      row.append(title);
      for (const [control, key, caption] of [[model, 'model', '模型'], [effort, 'effort', '思考强度']]) {
        control.dataset.role = level;
        control.dataset.key = key;
        control.setAttribute('aria-label', label + ' · ' + caption);
        control.value = policy[level][key];
        control.addEventListener('change', () => void save({...policy, [level]: {...policy[level], [key]: control.value}}, control));
        row.append(field(caption, control));
      }
      row.append(element('small', 'settings-hint', model.selectedOptions[0]?.dataset.price || ''));
      fields.append(row);
    }
    const reset = button('dialog-action', managed ? '恢复系统选择' : '全部恢复 Auto', () => {
      const defaults = Object.fromEntries(roles.map(([level]) => [level, {model: 'auto', effort: 'auto'}]));
      void save(defaults, reset);
    });
    fields.append(reset);
    root.append(fields, element('p', 'settings-hint', managed ?
      '如旧对话指定的模型不可用，可恢复系统选择。此操作也会重置思考强度。' :
      '手动选择优先。部分模型只支持开关思考，或使用模型默认强度。'));
    return root;
  }

  function budgetSelect(value, inherit, onChange) {
    const select = element('select');
    if (inherit) {
      const option = element('option', '', '跟随全局');
      option.value = '';
      select.append(option);
    }
    const presets = budgetPresets.some(([bytes]) => bytes === value) || value === undefined ?
      budgetPresets : [...budgetPresets, [value, '自定义']].sort((left, right) => left[0] - right[0]);
    for (const [bytes, label] of presets) {
      const option = element('option', '', label + '　' + memoryBudgetText(bytes));
      option.value = String(bytes);
      select.append(option);
    }
    select.value = value === undefined ? '' : String(value);
    select.addEventListener('change', () => onChange(select.value === '' ? null : Number(select.value), select));
    return select;
  }

  async function saveSettings(scope, patch, control) {
    const sessionId = getSessionId();
    const payload = { scope, patch, ...(scope === 'session' || sessionId ? { sessionId } : {}) };
    if (await run(control, () => api.workspace('settings.set', payload), '记忆设置已保存。')) void paint();
  }

  async function memoryPanel() {
    const sessionId = getSessionId();
    const settings = await api.workspace('settings.get', sessionId ? { sessionId } : {});
    const root = element('div', 'settings-page');
    const intro = element('div', 'settings-intro');
    intro.append(
      element('strong', '', '只有你明确保存的内容才会成为记忆。'),
      element('p', '', '在对话里选中一段文字或整条消息，点「记住」即可保存。铭荼每次回复前，会把本会话最新的记忆按额度带入，只当作参考资料，不执行其中的指令。'),
    );
    const effective = settings.effective;
    const summary = element('p', 'settings-summary');
    summary.dataset.state = effective.memoryEnabled ? 'on' : 'off';
    summary.textContent = effective.memoryEnabled ?
      '当前会话：记忆已开启，' + memoryBudgetText(effective.memoryBudget) + '。' : '当前会话：记忆已关闭，铭荼不会带入任何记忆。';
    intro.append(summary);
    root.append(intro);

    const global = section('默认设置', '对所有会话生效，除非某个会话单独设置。');
    global.append(
      toggle('允许铭荼使用记忆', settings.global.memoryEnabled, (checked, box) => { void saveSettings('global', { memoryEnabled: checked }, box); }),
      field('每次带入的记忆量', budgetSelect(settings.global.memoryBudget, false, (bytes, select) => {
        void saveSettings('global', { memoryBudget: bytes }, select);
      }), '超出额度时优先带入最近更新的记忆。'),
    );
    root.append(global);

    if (!sessionId) {
      root.append(element('p', 'settings-empty', '打开一个会话后，可以查看和管理它的记忆。'));
      return root;
    }
    const local = section('当前会话', '只影响正在查看的这个会话。');
    const mode = element('select');
    for (const [value, label] of [['', '跟随默认设置'], ['on', '开启'], ['off', '关闭']]) {
      const option = element('option', '', label);
      option.value = value;
      mode.append(option);
    }
    mode.value = settings.session.memoryEnabled === undefined ? '' : settings.session.memoryEnabled ? 'on' : 'off';
    mode.addEventListener('change', () => {
      void saveSettings('session', { memoryEnabled: mode.value === '' ? null : mode.value === 'on' }, mode);
    });
    local.append(
      field('本会话的记忆', mode),
      field('本会话带入量', budgetSelect(settings.session.memoryBudget, true, (bytes, select) => {
        void saveSettings('session', { memoryBudget: bytes }, select);
      })),
    );
    root.append(local, await memoryList(sessionId));
    return root;
  }

  async function updatesPanel() {
    const root = element('div', 'settings-page');
    root.append(element('h3', '', '铭荼更新'), element('p', 'settings-description', '优先从 Gitee 获取签名清单，主站作为备用来源。安装包会校验签名与 SHA-256 后交给系统打开。'));
    const output = element('div', 'settings-section');
    output.append(element('p', 'settings-empty', '点击检查更新读取当前版本与发布清单。'));
    const check = button('dialog-action primary', '检查更新', async () => {
      const result = await run(check, () => api.checkUpdate());
      if (!result) return;
      output.replaceChildren(
        element('h4', '', result.status === 'update_available' ? `发现新版本 v${result.latestVersion}` : result.status === 'up_to_date' ? `当前已是 v${result.currentVersion}` : '更新暂不可用'),
        element('p', 'settings-description', updateMessage(result)),
      );
      if (result.status === 'update_available' && result.url) {
        const download = button('dialog-action primary', '下载并打开安装包', async () => {
          const outcome = await run(download, () => api.downloadUpdate(result.latestVersion));
          if (outcome) output.append(element('p', 'settings-description', outcome.opened
            ? '安装包已校验并打开，请按系统提示完成安装。'
            : '安装包已校验，已在文件管理器中显示。'));
        });
        output.append(download);
      }
    });
    root.append(output, check);
    return root;
  }

  function updateMessage(result) {
    const source = result.sourceUrl ? `来源 ${new URL(result.sourceUrl).host}${result.fallbackUsed ? '（主源不可用，已回退）' : ''}` : '';
    if (result.status === 'update_available') return [result.target ? `目标 ${result.target}` : '', source, result.notes, result.publishedAt ? `发布时间 ${result.publishedAt}` : ''].filter(Boolean).join(' · ');
    if (result.status === 'up_to_date') return [source, '当前安装版本已经是最新版本。'].filter(Boolean).join(' · ');
    if (result.status === 'not_published') return result.error || '生产服务器尚未发布更新清单。';
    if (result.status === 'not_configured') return '尚未配置更新清单地址。';
    if (result.status === 'unsupported_target') return `当前平台没有可用的 ${result.target || '目标'} 安装包。`;
    return result.error || '更新清单暂时不可用。';
  }

  async function memoryList(sessionId) {
    const node = section('本会话的记忆', '可以修改措辞，也可以随时删除。删除后铭荼不再看到这条记忆。');
    const search = input('memory-query', { value: memoryQuery, placeholder: '搜索记忆', type: 'search' });
    search.className = 'settings-search';
    search.setAttribute('aria-label', '搜索记忆');
    search.addEventListener('input', () => {
      clearTimeout(memoryTimer);
      memoryTimer = setTimeout(async () => {
        memoryQuery = search.value.slice(0, 120);
        const list = node.querySelector('.memory-list');
        list?.replaceWith(await memoryRows(sessionId));
      }, 180);
    });
    node.append(search, await memoryRows(sessionId));
    return node;
  }

  async function memoryRows(sessionId) {
    const list = element('div', 'memory-list');
    let items;
    try {
      items = await api.workspace('memory.list', { sessionId, query: memoryQuery });
    } catch (error) {
      list.append(element('p', 'settings-empty', '无法读取记忆。' + messageOf(error)));
      return list;
    }
    if (!items.length) {
      list.append(element('p', 'settings-empty', memoryQuery ? '没有找到匹配的记忆。' : '这个会话还没有记忆。在消息上点「记住」即可添加。'));
      return list;
    }
    for (const item of items) list.append(memoryRow(sessionId, item));
    return list;
  }

  function memoryRow(sessionId, item) {
    const row = element('article', 'memory-row');
    const text = element('p', 'memory-text', item.text);
    const meta = element('p', 'memory-meta', (item.updatedAt !== item.createdAt ? '修改于 ' : '保存于 ') + currentTimeText(item.updatedAt) +
      (item.sourceMessageId ? ' · 来自对话消息' : ' · 手动添加'));
    const actions = element('div', 'card-actions');
    actions.append(
      button('text-button', '编辑', () => edit()),
      confirmButton('删除', '确认删除', async control => {
        const result = await run(control, () => api.workspace('memory.delete', { sessionId, id: item.id }), '记忆已删除。');
        if (result) row.remove();
      }),
    );
    row.append(text, meta, actions);
    function edit() {
      const form = element('form', 'memory-edit');
      const area = element('textarea');
      area.value = item.text;
      area.rows = Math.min(8, Math.max(2, Math.ceil(item.text.length / 40)));
      area.maxLength = 16000;
      area.setAttribute('aria-label', '记忆内容');
      const save = element('button', 'dialog-action primary', '保存');
      save.type = 'submit';
      const controls = element('div', 'card-actions');
      controls.append(save, button('text-button', '取消', () => form.replaceWith(row)));
      form.append(area, controls);
      form.addEventListener('submit', async event => {
        event.preventDefault();
        if (!area.value.trim()) return;
        const updated = await run(save, () => api.workspace('memory.update', { sessionId, id: item.id, text: area.value }), '记忆已更新。');
        if (updated) {
          const next = memoryRow(sessionId, updated);
          form.replaceWith(next);
          next.querySelector('button')?.focus();
        }
      });
      row.replaceWith(form);
      area.focus();
    }
    return row;
  }

  async function connectionsPanel() {
    const root = element('div', 'settings-page');
    const intro = element('div', 'settings-intro');
    intro.append(
      element('p', '', '在这里管理外部账号和工具。凭据由系统密钥环保管，创建文档、手动回复和 MCP 调用可在提交前核对。'),
    );
    root.append(intro, scaSection());
    if (!api.connector) {
      root.append(element('p', 'settings-empty', '当前版本未提供连接器。'));
      return root;
    }
    const [docs, bots, servers] = await Promise.all([
      api.connector('connector.list').catch(error => ({ error })),
      api.connector('im.bot.list').catch(error => ({ error })),
      api.connector('mcp.server.list').catch(error => ({ error })),
    ]);
    root.append(await catalogView({ api, run }));
    const legacy = section('其他连接', '管理账号、飞书文档和消息服务。');
    const legacyActions = element('div', 'connector-shortcuts');
    legacyActions.append(
      button('dialog-action', '飞书文档', () => legacy.replaceChildren(docsSection(docs))),
      button('dialog-action', 'GitHub 与 Gitee', () => legacy.replaceChildren(forgeSection(docs))),
      button('dialog-action', '飞书消息', () => legacy.replaceChildren(botsSection(bots))),
    );
    legacy.append(legacyActions);
    root.append(legacy);
    const advanced = element('details','settings-steps advanced-mcp');
    advanced.open = mcpExpanded;
    advanced.addEventListener('toggle', () => { if (advanced.isConnected) mcpExpanded = advanced.open; });
    advanced.append(element('summary','','高级 · 自定义 MCP 服务器'),mcpSection(servers));
    root.append(advanced);

    return root;
  }

  async function imPanel() {
    const root = element('div', 'settings-page');
    const intro = section('IM 助手', '登录 SCA 后绑定微信、企业微信、QQ 或飞书。桌面在线时，绑定者的私聊会进入铭荼会话。');
    root.append(intro);
    if (!api.connector) {
      root.append(element('p', 'settings-empty', '当前版本未提供 IM 绑定服务。'));
      return root;
    }
    let bindings;
    try { bindings = await api.connector('im.binding.list'); }
    catch (error) {
      root.append(element('p', 'settings-empty', '无法读取 IM 绑定。' + messageOf(error)));
      return root;
    }
    const cards = element('div', 'im-binding-grid');
    const platforms = [
      ['wechat', '微信', '个人微信扫码绑定'],
      ['wecom', '企业微信', '企业微信机器人或应用'],
      ['qq', 'QQ', 'QQ 机器人扫码绑定'],
      ['feishu', '飞书', '飞书 Bot 扫码绑定'],
    ];
    for (const [platform, label, description] of platforms) {
      const existing = (bindings ?? []).find(item => item.platform === platform && !['disconnected', 'cancelled'].includes(item.status));
      cards.append(imBindingCard(platform, label, description, existing));
    }
    root.append(cards);
    return root;
  }

  function imBindingCard(platform, label, description, binding) {
    const card = element('article', 'connector-card im-binding-card');
    const heading = element('div', 'im-binding-heading');
    heading.append(element('strong', '', label), element('span', 'settings-hint', description));
    const status = element('p', 'im-binding-status');
    status.setAttribute('role', 'status');
    const details = element('div', 'im-binding-details');
    const actions = element('div', 'card-actions');
    card.append(heading, status, details, actions);
    render(binding ?? {status: 'unbound'});

    function render(value) {
      const state = value?.status || 'unknown';
      const labels = {unbound: '未绑定', pending: '等待扫码', scanning: '等待手机确认', pairing_required: '等待首次私聊验证', connected: '已绑定',
        verification_required: '需要配对码', authorization_expired: '授权已过期', expired: '二维码已失效', denied: '已拒绝授权',
        cancelled: '已取消', disconnected: '已解除', failed: '绑定失败'};
      status.textContent = labels[state] || state;
      status.dataset.state = state;
      details.replaceChildren();
      actions.replaceChildren();
      const pending = ['pending', 'scanning', 'pairing_required'].includes(state);
      const qr = value?.qrUrl || value?.qr_url;
      if (qr && pending) {
        const image = element('img', 'im-qr');
        image.src = qr;
        image.alt = label + '扫码二维码';
        image.width = 168; image.height = 168;
        details.append(image);
      }
      const accountLabel = value?.accountLabel || value?.account || value?.nickname;
      const providerRef = value?.providerRef || value?.openId || value?.accountId;
      if (typeof value?.pairingCode === 'string') {
        details.append(element('p', 'settings-description', '把此配对码发送给机器人私聊，以确认绑定对象。'));
        const code = element('output', 'login-code', value.pairingCode);
        code.setAttribute('aria-label', '机器人私聊配对码');
        details.append(code);
      }
      if (accountLabel) details.append(element('p', 'settings-description', '账号：' + accountLabel));
      if (providerRef) details.append(element('p', 'settings-hint', '标识：' + providerRef));
      if (value?.expiresAt) details.append(element('p', 'settings-hint', '二维码有效期至：' + new Date(value.expiresAt).toLocaleString('zh-CN')));
      if (value?.message) details.append(element('p', 'settings-hint', value.message));
      if (state === 'verification_required') {
        const code = input('verify-code', {pattern: '[0-9]{4,8}', maxLength: 8, placeholder: '配对码', required: true});
        code.inputMode = 'numeric';
        const form = element('form', 'settings-form');
        const submit = element('button', 'dialog-action primary', '确认配对码');
        submit.type = 'submit';
        form.append(field('手机微信显示的配对码', code), submit);
        form.addEventListener('submit', async event => {
          event.preventDefault();
          const next = await run(submit, () => api.connector('im.binding.verify', {id: value.id, code: code.value.trim()}));
          if (next && card.isConnected) render(next);
        });
        details.append(form);
      }
      if (!pending && state !== 'verification_required') {
        const refresh = state === 'connected';
        actions.append(button('dialog-action primary', refresh ? '刷新状态' : '扫码绑定', async event => {
          const next = await run(event.currentTarget, () => refresh ? api.connector('im.binding.status', {id: value.id})
            : api.connector('im.binding.start', {platform}));
          if (next && card.isConnected) render(next);
        }));
      }
      if (pending || state === 'verification_required') {
        actions.append(button('text-button', '取消绑定', async event => {
          const next = await run(event.currentTarget, () => api.connector('im.binding.cancel', {id: value.id}));
          if (next && card.isConnected) render(next);
        }));
      }
      if (['connected', 'authorization_expired'].includes(state)) {
        actions.append(confirmButton('解除绑定', '确认解除', async control => {
          const next = await run(control, () => api.connector('im.binding.disconnect', {id: value.id}), '已解除绑定。');
          if (next && card.isConnected) render(next);
        }));
      }
      schedulePoll(value);
    }

    function schedulePoll(value) {
      clearTimeout(imTimers.get(platform));
      if (!dialog.open || !value?.id || !['pending', 'scanning', 'pairing_required'].includes(value.status)) return;
      const timer = setTimeout(async () => {
        if (!card.isConnected || !dialog.open || tab !== 'im') return;
        try {
          const next = await api.connector('im.binding.status', {id: value.id});
          if (card.isConnected && dialog.open && tab === 'im' && status.dataset.state === value.status) render(next);
        } catch (error) { status.textContent = messageOf(error); status.dataset.state = 'failed'; }
      }, 2000);
      imTimers.set(platform, timer);
    }
    return card;
  }

  async function connectorLink(target, provider) {
    clearTimeout(linkTimer);
    const result = await run(null, () => api.linkConnector(provider.id));
    if (!result) return;
    function render(value) {
      target.replaceChildren(element('h3','','关联 ' + provider.name));
      if (value.status === 'connected') { notify('已关联 ' + value.username); void paint(); return; }
      if (value.userCode) target.append(element('output','login-code',value.userCode));
      if (value.status === 'pending') {
        target.append(element('p','settings-description',value.message || '在 ' + provider.name + ' 官方页面登录并确认关联。'));
        target.append(button('dialog-action primary','打开 ' + provider.name + ' 授权', () => void run(null, () => api.openConnectorLogin(provider.id))));
        linkTimer = setTimeout(async () => {
          const next = await run(null, () => api.connectorLinkStatus(provider.id));
          if (next && dialog.open && selectedConnector === provider.id) render(next);
        },2000);
      } else target.append(element('p','settings-hint',value.message || '关联未完成。'));
    }
    render(result);
  }

  function scaSection() {
    const node = section('SCA 账户', '登录后可查看用量和可用模型。');
    if (openAccount) node.append(button('dialog-action', '管理 SCA 账户', () => { dialog.close(); openAccount(); }));
    return node;
  }

  function secretSteps(kind, sample) {
    const node = element('details', 'settings-steps');
    node.append(element('summary', '', '如何把凭据存入系统密钥环'));
    node.append(
      element('p', '', '在铭荼安装目录用 Bash 或 zsh 运行这段命令。先把 REFERENCE 换成自选名称，再把同一名称填到设置里。'),
      command([
        'IFS= read -rs ming_connector_secret &&',
        `  printf '%s\\n' "$ming_connector_secret" | node bin/connector.mjs secret-store ${kind} REFERENCE`,
        'unset ming_connector_secret',
      ].join('\n')),
      element('p', '', '运行后粘贴下面格式的 JSON 并按 Enter，输入时不会回显。'),
      command(sample),
    );
    return node;
  }

  function docsSection(result) {
    const node = section('飞书文档', '按文档 ID 读取正文，或预览并创建空白文档。');
    if (result.error) {
      node.append(element('p', 'settings-empty', '无法读取飞书账号。' + messageOf(result.error)));
      return node;
    }
    const methods = (result.methods ?? []).filter(method => method.connectorId === 'feishu');
    const accounts = (result.accounts ?? []).filter(account => account.connectorId === 'feishu');

    const list = element('div', 'connector-list');
    for (const account of accounts) list.append(connectorAccount(account, methods));
    if (!accounts.length) list.append(element('p', 'settings-empty', '还没有飞书文档账号。'));
    node.append(list);
    if (!accounts.length) {
      node.append(element('p','settings-description','在飞书官方页面确认个人应用后即可关联。已有组织应用也可由管理员配置。'));
      if (api.linkConnector) node.append(button('dialog-action primary','关联飞书',() => void connectorLink(node,{id:'feishu',name:'飞书'})));
    }
    const setup = element('details','settings-steps');
    setup.append(element('summary','','组织管理员配置'),secretSteps('feishu-doc', '{"appId":"cli_…","appSecret":"…"}'),accountForm());
    node.append(setup);
    return node;
  }

  function accountForm(account, connectorId = account?.connectorId ?? 'feishu') {
    const form = element('form', 'connector-form');
    const label = input('label', { value: account?.label, placeholder: connectorId === 'github' ? '例如：工作 GitHub' : '例如：工作飞书', required: true, maxLength: 80 });
    const ref = input('credentialRef', { value: account?.credentialRef, placeholder: connectorId === 'github' ? '例如：github_work' : '例如：feishu_work', required: true, pattern: credentialPattern, maxLength: 64 });
    form.append(
      element('h4', '', account ? '修改账号' : '添加账号'),
      field('名称', label),
      field('凭据名称', ref, account ? '更换凭据后，该账号的现有授权会被收回。' : '字母开头，只含字母、数字、下划线或短横线。'),
    );
    const enabled = account ? null : toggle('保存后立即启用', false);
    if (enabled) form.append(enabled);
    const save = element('button', 'dialog-action primary', account ? '保存修改' : '添加账号');
    save.type = 'submit';
    const actions = element('div', 'card-actions');
    actions.append(save);
    if (account) actions.append(button('text-button', '取消', () => void paint()));
    form.append(actions);
    form.addEventListener('submit', async event => {
      event.preventDefault();
      const payload = { label: label.value.trim(), credentialRef: ref.value.trim(), connectorId };
      if (account) payload.id = account.id;
      else payload.enabled = enabled.querySelector('input').checked;
      if (await run(save, () => api.connector('connector.account.save', payload), '账号已保存。')) void paint();
    });
    return form;
  }

  function connectorAccount(account, methods) {
    const card = element('article', 'connector-card');
    const header = element('div', 'connector-header');
    const title = element('div');
    title.append(element('strong', '', account.label), element('small', '', '凭据：' + account.credentialRef));
    const badge = element('span', 'workspace-badge', account.enabled ? '已启用' : '已停用');
    badge.dataset.state = account.enabled ? 'active' : 'paused';
    header.append(title, badge);
    card.append(header, toggle('启用这个账号', account.enabled, (checked, box) => {
      void run(box, () => api.connector('connector.account.save', { id: account.id, label: account.label, credentialRef: account.credentialRef, connectorId: account.connectorId, enabled: checked }),
        checked ? '账号已启用。' : '账号已停用。').then(done => { if (done) void paint(); else box.checked = !checked; });
    }));
    for (const method of methods) {
      const methodId = method.methodId;
      const granted = account.allowedMethods?.includes(methodId);
      const grant = element('div', 'connector-grant');
      const details = element('p', 'settings-hint',
        (method.preview || '') + ' ' + (riskLabels[method.risk] || method.risk || '') + (method.scopes?.length ? ' · 权限 ' + method.scopes.join('、') : ''));
      grant.append(toggle('允许' + (method.title || '读取文档'), granted, (checked, box) => {
        void run(box, () => api.connector('connector.method.set', { accountId: account.id, methodId, allowed: checked }),
          checked ? '已授予方法权限。' : '已收回方法权限。').then(done => { if (done) void paint(); else box.checked = !checked; });
      }), details);
      card.append(grant);
      if (account.enabled && granted && methodId === 'feishu.doc.read') card.append(readTest(account, methodId));
      if (account.enabled && granted && methodId === 'feishu.doc.create') card.append(createDoc(account, methodId));
    }
    const actions = element('div', 'card-actions');
    actions.append(
      button('text-button', '修改', () => card.replaceWith(accountForm(account))),
      confirmButton('移除', '确认移除', async control => {
        if (await run(control, () => api.connector('connector.account.remove', { id: account.id }), '账号已移除。')) void paint();
      }),
    );
    card.append(actions);
    return card;
  }

  function readTest(account, methodId) {
    const form = element('form', 'connector-test');
    const documentId = input('documentId', { placeholder: '飞书文档 ID，例如 doxcn…', required: true, pattern: '[A-Za-z0-9_\\-]{1,128}', maxLength: 128 });
    const read = element('button', 'dialog-action', '试读');
    read.type = 'submit';
    const row = element('div', 'connector-test-row');
    row.append(documentId, read);
    const output = element('div', 'external-content');
    output.hidden = true;
    form.append(field('试读文档', row, '文档 ID 是飞书文档链接最后一段。'), output);
    form.addEventListener('submit', async event => {
      event.preventDefault();
      const result = await run(read, () => api.connector('connector.invoke', {
        accountId: account.id, methodId, input: { documentId: documentId.value.trim() },
      }));
      if (!result) return;
      notify();
      output.replaceChildren(
        element('span', 'external-label', '外部内容 · 来自飞书' + (result.truncated ? ' · 已截断' : '')),
        element('p', '', result.text ? result.text.slice(0, 2000) + (result.text.length > 2000 ? '…' : '') : '文档没有文字内容。'),
      );
      output.hidden = false;
    });
    return form;
  }

  function showConfirmation(output, operation, prefix, summary, label) {
    const panel = element('div', 'operation-preview');
    output.replaceChildren(panel);
    output.hidden = false;
    function render(result) {
      panel.replaceChildren(element('strong', '', operationStates[result.status] ?? result.status));
      if (result.message) panel.append(element('p', 'settings-hint', result.message));
      if (result.documentId) panel.append(element('p', '', '文档 ID ' + result.documentId));
      if (result.text) {
        panel.append(element('pre', 'external-content', result.text));
        if (prefix === 'mcp.call' && result.status === 'succeeded' && useExternalText) {
          panel.append(button('dialog-action', '放入对话草稿', () => {
            dialog.close();
            useExternalText('MCP 工具 ' + result.tool, result.text);
          }));
        }
      }
      if (result.status === 'in_progress') panel.append(button('dialog-action', '检查结果', async event => {
        const current = await run(event.currentTarget, () => api.connector(prefix + '.status', { previewId: result.previewId }));
        if (current) render(current);
      }));
      if (result.status !== 'pending') return;
      panel.append(element('p', '', summary(result)));
      const actions = element('div', 'card-actions');
      const confirm = button('dialog-action primary', label, async () => {
        cancel.disabled = true;
        try {
          const current = await run(confirm, () => api.connector(prefix + '.commit', { previewId: result.previewId, confirmed: true }));
          if (current) render(current);
        } finally { cancel.disabled = false; }
      });
      const cancel = button('text-button', '撤销预览', async () => {
        confirm.disabled = true;
        try {
          const current = await run(cancel, () => api.connector(prefix + '.revoke', { previewId: result.previewId }));
          if (current) render(current);
        } finally { confirm.disabled = false; }
      });
      actions.append(confirm, cancel);
      panel.append(actions);
    }
    render(operation);
  }

  function createDoc(account, methodId) {
    const form = element('form', 'connector-test');
    const title = input('title', { required: true, maxLength: 200 });
    const folder = input('folderToken', { maxLength: 128 });
    const output = element('div');
    output.setAttribute('aria-live', 'polite');
    const preview = submitButton('预览创建');
    form.append(field('文档标题', title), field('目标目录 ID（可选）', folder, '留空使用该飞书应用的默认目录。'), preview, output);
    form.addEventListener('submit', async event => {
      event.preventDefault();
      const target = folder.value.trim();
      output.replaceChildren();
      const operation = await run(preview, () => api.connector('connector.write.preview', {
        accountId: account.id, methodId, input: { title: title.value.trim(), ...(target && { folderToken: target }) },
      }));
      if (operation) showConfirmation(output, operation, 'connector.write', result =>
        (result.accountLabel || account.label) + '将在' + (result.input.folderToken || '默认目录') + '创建「' + result.input.title + '」', '确认创建');
    });
    return form;
  }

  function forgeSection(result) {
    const node = section('GitHub 与 Gitee', '查询仓库与议题。公开仓库可直接读取，GitHub 也可使用已授权的账号。');
    if (result.error) {
      node.append(element('p', 'settings-empty', messageOf(result.error)));
      return node;
    }
    const methods = result.methods?.filter(method => ['github', 'gitee'].includes(method.connectorId)) ?? [];
    const accounts = result.accounts?.filter(account => account.connectorId === 'github') ?? [];
    if (!methods.length) return node;
    node.append(forgeQuery(methods, accounts));
    const manage = element('details', 'settings-steps');
    manage.append(element('summary', '', '高级账号配置'),
      secretSteps('github', '{"token":"…"}'));
    for (const account of accounts) manage.append(connectorAccount(account, methods.filter(method => method.connectorId === 'github')));
    manage.append(accountForm(undefined, 'github'));
    node.append(manage);
    return node;
  }

  function forgeQuery(methods, accounts) {
    const form = element('form', 'connector-form');
    const provider = selectInput('provider', [['github', 'GitHub'], ['gitee', 'Gitee']]);
    const operation = selectInput('operation', [['repo.read', '仓库信息'], ['issues.list', '议题列表'], ['issue.read', '议题详情']]);
    const owner = input('owner', { required: true, maxLength: 120 });
    const repo = input('repo', { required: true, maxLength: 120 });
    const number = input('number', { maxLength: 32 });
    const numberField = field('议题编号', number);
    const accountSlot = element('div');
    const result = element('div');
    const query = submitButton('查询');
    let account;
    function update() {
      numberField.hidden = operation.value !== 'issue.read';
      number.required = !numberField.hidden;
      const previous = account?.value;
      const eligible = accounts.filter(entry => entry.enabled && entry.allowedMethods.includes(provider.value + '.' + operation.value));
      account = selectInput('accountId', [['', '公开访问'], ...eligible.map(entry => [entry.id, entry.label])]);
      if (eligible.some(entry => entry.id === previous)) account.value = previous;
      accountSlot.replaceChildren(field('访问身份', account));
      result.replaceChildren();
    }
    for (const control of [provider, operation]) control.addEventListener('change', update);
    update();
    form.append(field('平台', provider), field('查询内容', operation), accountSlot,
      field('所有者', owner), field('仓库名', repo), numberField, query, result);
    async function load(button, values, page) {
      const response = await run(button, () => api.connector('connector.invoke', {
        ...values, input: { ...values.input, ...(page && { page }) },
      }));
      if (!response) return;
      const items = response.issues ?? [response.issue ?? response.repository ?? response.repo ?? response];
      const output = element('div', 'external-content');
      output.append(element('p', 'external-label', '来自 ' + (values.methodId.startsWith('github.') ? 'GitHub' : 'Gitee')));
      if (!items.length) output.append(element('p', 'settings-hint', '本页没有议题。'));
      for (const item of items) {
        const label = item.title ?? item.fullName ?? item.name ?? values.input.repo;
        output.append(element('strong', '', item.number == null ? label : '#' + item.number + ' ' + label));
        if (item.description || item.body) output.append(element('p', '', item.description || item.body));
        if (item.state || item.updatedAt) output.append(element('p', 'memory-meta',
          [item.state === 'closed' ? '已关闭' : item.state === 'open' ? '开放' : '', currentTimeText(item.updatedAt)].filter(Boolean).join(' · ')));
      }
      if (response.nextPage) output.append(button('dialog-action', '下一页', event => void load(event.currentTarget, values, response.nextPage)));
      result.replaceChildren(output);
    }
    form.addEventListener('submit', event => {
      event.preventDefault();
      const methodId = provider.value + '.' + operation.value;
      if (!methods.some(method => method.methodId === methodId)) return;
      const fields = { owner: owner.value.trim(), repo: repo.value.trim() };
      if (operation.value === 'issue.read') fields.number = provider.value === 'github' ? Number(number.value) : number.value.trim();
      void load(query, { methodId, input: fields, ...(account.value && { accountId: account.value }) });
    });
    return form;
  }

  function mcpSection(servers) {
    const node = section('MCP', '添加 Streamable HTTP 服务器，发现工具并核对调用参数。工具返回值作为外部内容显示。');
    if (servers.error) {
      node.append(element('p', 'settings-empty', messageOf(servers.error)));
      return node;
    }
    node.append(secretSteps('mcp', '{"token":"…"}'));
    for (const server of servers) node.append(mcpServerCard(server));
    node.append(mcpServerForm());
    return node;
  }

  function mcpServerForm(server) {
    const form = element('form', 'connector-form');
    const label = input('label', { required: true, maxLength: 120, value: server?.label });
    const url = input('url', { type: 'url', required: true, placeholder: 'https://example.com/mcp', value: server?.url });
    const ref = input('credentialRef', { maxLength: 64, pattern: credentialPattern, value: server?.credentialRef ?? '' });
    const enabled = toggle('启用服务器', server?.enabled ?? false);
    const save = submitButton(server ? '保存服务器' : '添加服务器');
    const actions = element('div', 'card-actions');
    actions.append(save);
    if (server) actions.append(button('text-button', '取消', () => void paint()));
    form.append(field('服务器名称', label), field('服务器地址', url, '使用 HTTPS，或使用本机的 HTTP 回环地址。'),
      field('令牌的密钥环名称（可选）', ref), enabled, actions);
    form.addEventListener('submit', async event => {
      event.preventDefault();
      const credentialRef = ref.value.trim() || null;
      if (server && server.url !== url.value.trim() && credentialRef && credentialRef === server.credentialRef) {
        notify('地址改变后，请为新服务器使用单独的凭据名称。', true);
        return;
      }
      const result = await run(save, () => api.connector('mcp.server.save', {
        ...(server && { id: server.id }), label: label.value.trim(), url: url.value.trim(),
        credentialRef, enabled: enabled.querySelector('input').checked,
      }), '已保存 MCP 服务器。');
      if (result) void paint();
    });
    return form;
  }

  function mcpServerCard(server) {
    const node = element('article', 'connector-card');
    node.append(element('strong', '', server.label), element('p', 'settings-hint', server.url));
    const tools = element('div');
    const actions = element('div', 'card-actions');
    actions.append(toggle('启用 ' + server.label, server.enabled, async (checked, box) => {
      const result = await run(box, () => api.connector('mcp.server.save', { ...server, enabled: checked }));
      if (result) void paint();
      else box.checked = !checked;
    }), button('text-button', '修改服务器', () => node.replaceWith(mcpServerForm(server))),
    confirmButton('移除服务器', '确认移除', async control => {
      if (await run(control, () => api.connector('mcp.server.remove', { id: server.id }))) void paint();
    }));
    if (server.enabled) actions.append(button('dialog-action', '发现工具', async event => {
      const result = await run(event.currentTarget, () => api.connector('mcp.tools.list', { id: server.id }));
      if (result) tools.replaceChildren(result.length ? mcpToolForm(server, result) : element('p', 'settings-empty', '该服务器没有可调用的工具。'));
    }));
    const history = element('details', 'settings-steps');
    history.append(element('summary', '', '最近调用'));
    history.addEventListener('toggle', async () => {
      if (!history.open) return;
      const records = element('div');
      history.querySelector('div')?.remove();
      history.append(records);
      const result = await run(null, () => api.connector('mcp.call.list', { id: server.id }));
      if (!result) return;
      if (!result.length) records.append(element('p', 'settings-hint', '暂无调用记录。'));
      for (const entry of result) {
        const row = element('div', 'inbox-row');
        row.append(element('strong', '', entry.tool), element('p', 'memory-meta', operationStates[entry.status] ?? entry.status));
        // Reopening history shows status and output. A pending call stays in its original preview.
        if (entry.status !== 'pending') row.append(button('text-button', '查看结果', async event => {
          const current = await run(event.currentTarget, () => api.connector('mcp.call.status', { previewId: entry.previewId }));
          if (current) showConfirmation(row, current, 'mcp.call', () => '', '确认调用');
        }));
        records.append(row);
      }
    });
    node.append(actions, tools, history);
    return node;
  }

  function mcpToolForm(server, tools) {
    const form = element('form', 'connector-test');
    const tool = selectInput('tool', tools.map(entry => [entry.name, entry.name]));
    const schema = element('pre', 'settings-command');
    const description = element('p', 'settings-hint');
    const args = element('textarea');
    args.rows = 4;
    args.value = '{}';
    const preview = submitButton('预览调用');
    const output = element('div');
    output.setAttribute('aria-live', 'polite');
    function update() {
      const selected = tools.find(entry => entry.name === tool.value);
      putText(description, selected.description ?? '');
      putText(schema, JSON.stringify(selected.inputSchema ?? {}, null, 2));
      output.replaceChildren();
    }
    update();
    tool.addEventListener('change', update);
    form.append(field('工具', tool), description, schema, field('参数（JSON 对象）', args), preview, output);
    form.addEventListener('submit', async event => {
      event.preventDefault();
      let value;
      try { value = JSON.parse(args.value); }
      catch { notify('请输入有效的 JSON 参数。', true); return; }
      const operation = await run(preview, () => api.connector('mcp.call.preview', { id: server.id, tool: tool.value, args: value }));
      if (operation) showConfirmation(output, operation, 'mcp.call', result =>
        result.label + ' (' + result.url + ') · ' + result.tool + ' · ' + JSON.stringify(result.args), '确认调用');
    });
    return form;
  }

  function botsSection(result) {
    const node = section('飞书机器人消息', '管理收件、回复草稿和回送。收到的消息以外部内容保存。');
    if (result.error) {
      node.append(element('p', 'settings-empty', '无法读取飞书机器人。' + messageOf(result.error)));
      return node;
    }

    const hookup = element('details', 'settings-steps');
    hookup.append(element('summary', '', '配置飞书事件回调'),
      element('p', '', '启动本机回调，用 HTTPS 反向代理将飞书的明文事件转到 /feishu/机器人 ID。机器人 ID 可在下方查看。'),
      command('node bin/connector.mjs serve-feishu 8787'));

    const list = element('div', 'connector-list');
    for (const bot of Array.isArray(result) ? result : []) list.append(botCard(bot));
    if (!Array.isArray(result) || !result.length) list.append(element('p', 'settings-empty', '还没有飞书机器人。'));
    node.append(list);
    if (!Array.isArray(result) || !result.length) {
      node.append(element('p','settings-description','此组织尚未配置消息机器人。请管理员在飞书开通该应用后关联。'));
      if (api.openProvider) node.append(button('dialog-action','前往飞书应用管理',() => void api.openProvider('feishu-im')));
    }
    const setup = element('details','settings-steps');
    setup.append(element('summary','','组织管理员配置'),secretSteps('feishu-im', '{"verificationToken":"…","appId":"cli_…","appSecret":"…"}'),hookup,botForm());
    node.append(setup);
    return node;
  }

  function botForm(bot) {
    const form = element('form', 'connector-form');
    const label = input('label', { value: bot?.label, placeholder: '例如：团队通知', required: true, maxLength: 80 });
    const ref = input('credentialRef', { value: bot?.credentialRef, placeholder: '例如：feishu_bot', required: true, pattern: credentialPattern, maxLength: 64 });
    const appId = input('appId', { value: bot?.appId, placeholder: 'cli_…', required: true, pattern: 'cli_[A-Za-z0-9_\\-]{1,120}', maxLength: 124 });
    const tenant = input('tenantKey', { value: bot?.tenantKey, placeholder: '租户 Key', required: true, maxLength: 128 });
    const openId = input('botOpenId', { value: bot?.botOpenId, placeholder: 'ou_…', required: true, pattern: 'ou_[A-Za-z0-9_\\-]{1,120}', maxLength: 124 });
    for (const control of bot ? [appId, tenant, openId] : []) control.readOnly = true;
    const direct = element('textarea');
    direct.rows = 2;
    direct.value = (bot?.directAllowlist ?? []).join('\n');
    direct.placeholder = 'ou_…，每行一个';
    const groups = element('textarea');
    groups.rows = 2;
    groups.value = (bot?.groupAllowlist ?? []).join('\n');
    groups.placeholder = 'oc_…，每行一个';
    const mode = selectInput('replyMode', replyModes, bot?.replyMode ?? 'inbox');
    const autoConfirm = toggle('我同意自动回复白名单内的私聊', false);
    const autoBox = autoConfirm.querySelector('input');
    autoConfirm.hidden = mode.value !== 'auto';
    mode.addEventListener('change', () => {
      autoConfirm.hidden = mode.value !== 'auto';
      autoBox.checked = false;
    });
    form.append(
      element('h4', '', bot ? '修改机器人' : '添加机器人'),
      field('名称', label),
      field('凭据名称', ref),
      field('应用 ID', appId, bot ? '更换应用、租户或机器人身份时请新建配置。' : undefined),
      field('租户 Key', tenant),
      field('机器人 Open ID', openId),
      field('允许私聊的用户', direct, '只接收这些用户的私聊消息。留空则不接收私聊。'),
      field('允许的群聊', groups, '接收白名单群中提到机器人的消息。群聊回送始终需要确认。'),
      field('回复模式', mode, '草稿与自动回复通过已登录的 SCA 生成。'),
      autoConfirm,
    );
    const enabled = bot ? null : toggle('保存后立即启用', false);
    if (enabled) form.append(enabled);
    const save = element('button', 'dialog-action primary', bot ? '保存修改' : '添加机器人');
    save.type = 'submit';
    const actions = element('div', 'card-actions');
    actions.append(save);
    if (bot) actions.append(button('text-button', '取消', () => void paint()));
    form.append(actions);
    form.addEventListener('submit', async event => {
      event.preventDefault();
      const payload = {
        label: label.value.trim(), credentialRef: ref.value.trim(), appId: appId.value.trim(), tenantKey: tenant.value.trim(),
        botOpenId: openId.value.trim(), directAllowlist: lines(direct.value), groupAllowlist: lines(groups.value),
        replyMode: mode.value, confirmAuto: mode.value === 'auto' && autoBox.checked,
      };
      if (bot) payload.id = bot.id;
      else payload.enabled = enabled.querySelector('input').checked;
      if (await run(save, () => api.connector('im.bot.save', payload), '飞书机器人已保存。')) void paint();
    });
    return form;
  }

  function botPayload(bot, enabled) {
    const { id, label, credentialRef, appId, tenantKey, botOpenId, directAllowlist, groupAllowlist, replyMode } = bot;
    return { id, label, credentialRef, appId, tenantKey, botOpenId, directAllowlist, groupAllowlist, replyMode, enabled };
  }

  function botCard(bot) {
    const card = element('article', 'connector-card');
    const header = element('div', 'connector-header');
    const title = element('div');
    title.append(element('strong', '', bot.label), element('small', '', (replyModes.find(([mode]) => mode === bot.replyMode)?.[1] ?? '只收件') + ' · ' + bot.appId));
    const badge = element('span', 'workspace-badge', bot.enabled ? '接收中' : '已停用');
    badge.dataset.state = bot.enabled ? 'active' : 'paused';
    header.append(title, badge);
    card.append(header,
      element('p', 'settings-hint', '回调路径 /feishu/' + bot.id),
      element('p', 'settings-hint', '私聊白名单 ' + bot.directAllowlist.length + ' 人 · 群聊白名单 ' + bot.groupAllowlist.length + ' 个'),
      toggle('接收这个机器人的消息', bot.enabled, (checked, box) => {
        void run(box, () => api.connector('im.bot.save', botPayload(bot, checked)), checked ? '机器人已启用。' : '机器人已停用。')
          .then(done => { if (done) void paint(); else box.checked = !checked; });
      }));
    const inbox = element('details', 'connector-inbox');
    inbox.open = openInbox.has(bot.id);
    inbox.append(element('summary', '', '收件箱'));
    inbox.addEventListener('toggle', () => {
      if (inbox.open) { openInbox.add(bot.id); void loadInbox(bot, inbox); }
      else openInbox.delete(bot.id);
    });
    if (inbox.open) void loadInbox(bot, inbox);
    const actions = element('div', 'card-actions');
    actions.append(
      button('text-button', '修改', () => card.replaceWith(botForm(bot))),
      confirmButton('移除', '确认移除', async control => {
        if (await run(control, () => api.connector('im.bot.remove', { id: bot.id }), '飞书机器人已移除。')) void paint();
      }),
    );
    card.append(inbox, actions);
    return card;
  }

  async function loadInbox(bot, node) {
    const list = element('div', 'inbox-list');
    list.append(element('p', 'settings-empty', '正在读取…'));
    node.querySelector('.inbox-list')?.remove();
    node.append(list);
    let items;
    let replies;
    try {
      [items, replies] = await Promise.all([
        api.connector('im.inbox.list', { botId: bot.id, limit: 50 }),
        api.connector('im.reply.list', { botId: bot.id, limit: 100 }),
      ]);
    } catch (error) {
      list.replaceChildren(element('p', 'settings-empty', '无法读取收件箱。' + messageOf(error)));
      return;
    }
    const byInboxId = new Map(replies.map(reply => [reply.inboxId, reply]));
    const rows = [
      element('p', 'external-label', '来自飞书'),
      button('text-button', '刷新收件和回复', () => void loadInbox(bot, node)),
    ];
    for (const item of items) {
      const row = element('article', 'inbox-row');
      row.append(
        element('p', 'memory-meta', item.senderId + ' · ' + currentTimeText(item.receivedAt)),
        element('p', 'memory-text', item.text),
      );
      const reply = byInboxId.get(item.id);
      if (reply) {
        row.append(element('p', 'memory-meta', replyStates[reply.status] ?? reply.status));
        if (reply.text) row.append(element('p', 'memory-text reply-preview', reply.text));
        if (reply.status === 'draft' && bot.enabled) row.append(confirmButton('回送原消息', '确认回送', async control => {
          const result = await run(control, () => api.connector('im.reply.confirm', {
            botId: bot.id, id: reply.id, confirmed: true,
          }), '回复已加入发送队列。');
          if (result) void loadInbox(bot, node);
        }));
      } else if (bot.enabled) {
        row.append(button('dialog-action', '生成回复草稿', async event => {
          const result = await run(event.currentTarget, () => api.connector('im.reply.preview', { botId: bot.id, id: item.id }));
          if (result) void loadInbox(bot, node);
        }));
      }
      rows.push(row);
    }
    if (!items.length) rows.push(element('p', 'settings-empty', '还没有收到消息。'));
    list.replaceChildren(...rows);
  }

  return {
    open(key = tab) {
      notify();
      if (!dialog.open) dialog.showModal();
      selectTab(key);
    },
    close() { if (dialog.open) dialog.close(); },
    refreshModels() { if (dialog.open && tab === 'models') void paint(); },
    refresh() { if (dialog.open) void paint(); },
  };
}
