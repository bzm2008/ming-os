import { element, button, messageOf } from './dom.mjs';

const categories = ['全部', '金融', '地图与生活', '办公与知识', '搜索与资讯', '开发', '设计'];

const bundledIcons = Object.freeze({
  coingecko: './assets/connector-coingecko.png',
  mapbox: './assets/connector-mapbox.png',
  stripe: './assets/connector-stripe.png',
  todoist: './assets/connector-todoist.png',
  paypal: './assets/connector-paypal.png',
  github: './assets/connector-github.png',
  gitee: './assets/connector-gitee.png',
  feishu: './assets/connector-feishu.png',
});

const categoryColors = Object.freeze({
  '地图与生活': ['#417257', '#eef6ee'],
  '金融': ['#0e7490', '#ecfeff'],
  '办公与知识': ['#2563eb', '#eff6ff'],
  '搜索与资讯': ['#7c3aed', '#f5f3ff'],
  '开发': ['#475569', '#f1f5f9'],
  '设计': ['#c2410c', '#fff7ed'],
});

const categoryPaths = Object.freeze({
  '地图与生活': '<path d="M32 51s15-17 15-28a15 15 0 0 0-30 0c0 11 15 28 15 28Z"/><circle cx="32" cy="23" r="5"/>',
  '金融': '<path d="M14 46h36M20 40V29m12 11V19m12 21V25"/><path d="m16 25 11-8 10 4 12-10"/>',
  '办公与知识': '<path d="M20 11h17l9 9v33H20z"/><path d="M37 11v11h10M27 31h12M27 38h12M27 45h8"/>',
  '搜索与资讯': '<circle cx="29" cy="28" r="13"/><path d="m39 38 11 11M22 28h14M29 21v14"/>',
  '开发': '<path d="m24 20-12 12 12 12M40 20l12 12-12 12M36 14l-8 36"/>',
  '设计': '<path d="M17 16h30v25H17z"/><path d="m22 35 8-9 6 6 4-4 7 7M25 47h14"/><circle cx="38" cy="23" r="2"/>',
});

function escapeXml(value) {
  return String(value ?? '').replace(/[&<>"']/g, character => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&apos;'}[character]));
}

function initials(item) {
  const words = String(item?.name ?? item?.id ?? '?').trim().split(/\s+/u).filter(Boolean);
  const value = words.length > 1 ? words.slice(0, 2).map(word => word[0]).join('') : [...(words[0] ?? '?')].slice(0, 2).join('');
  return value.toUpperCase() || '?';
}

export function connectorIcon(item, base = import.meta.url) {
  const bundled = bundledIcons[item?.id] ||
    (typeof item?.icon?.src === 'string' && item.icon.src.startsWith('./assets/') ? item.icon.src : null);
  if (bundled) return new URL(bundled, base).href;
  const [foreground, background] = categoryColors[item?.category] || ['#526860', '#edf3ef'];
  const label = escapeXml(initials(item));
  const path = categoryPaths[item?.category] || categoryPaths['办公与知识'];
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" role="img" aria-label="${escapeXml(item?.name || '连接器')}"><rect width="64" height="64" rx="16" fill="${background}"/><g fill="none" stroke="${foreground}" stroke-width="3" stroke-linecap="round" stroke-linejoin="round">${path}</g><circle cx="50" cy="50" r="10" fill="${foreground}"/><text x="50" y="54" text-anchor="middle" font-family="system-ui,sans-serif" font-size="9" font-weight="700" fill="#fff">${label}</text></svg>`;
  return 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg);
}

export async function catalogView({ api, run }) {
  const node = element('section', 'settings-section connector-catalog-section');
  node.append(element('h3', '', '连接器目录'), element('p', 'settings-description', '选择预置服务，完成关联后即可发现工具。'));
  const controls = element('div', 'catalog-controls');
  const search = element('input', 'settings-search');
  search.type = 'search';
  search.placeholder = '搜索服务';
  search.setAttribute('aria-label', '搜索服务');
  const category = element('select', 'catalog-category');
  for (const value of categories) category.append(element('option', '', value));
  controls.append(search, category);
  node.append(controls);
  const list = element('div', 'catalog-list');
  node.append(list);
  let entries;
  try { entries = await api.connector('mcp.catalog.list'); }
  catch (error) { list.append(element('p', 'settings-empty', '无法读取连接器目录。' + messageOf(error))); return node; }
  function paint() {
    const query = search.value.trim().toLowerCase();
    const selected = category.value;
    list.replaceChildren();
    const visible = entries.filter(item => (!query || [item.name, item.description, item.category].join(' ').toLowerCase().includes(query)) &&
      (selected === '全部' || item.category === selected));
    if (!visible.length) { list.append(element('p', 'settings-empty', '没有匹配的连接器。')); return; }
    for (const item of visible) list.append(card(item));
  }
  function card(item) {
    const row = element('article', 'catalog-card');
    const header = element('div', 'catalog-card-header');
    const identity = element('div', 'catalog-card-identity');
    const icon = element('img', 'catalog-logo');
    icon.src = connectorIcon(item);
    icon.alt = item.icon?.alt || `${item.name} 图标`;
    icon.loading = 'lazy';
    icon.decoding = 'async';
    const copy = element('div', 'catalog-card-copy');
    copy.append(element('strong', '', item.name), element('span', 'catalog-category-label', item.category));
    identity.append(icon, copy);
    header.append(identity);
    row.append(header, element('p', 'settings-hint', item.description));
    const state = element('p', 'catalog-state');
    const server = item.server;
    const connected = item.status === 'connected';
    state.textContent = item.status === 'unavailable' ? item.unavailableReason : connected ?
      '已连接' + (server?.toolCount == null ? '' : ' · ' + server.toolCount + ' 个工具') : server ? '未连接' : '可关联';
    row.append(state);
    const actions = element('div', 'card-actions');
    if (item.status === 'unavailable') { row.append(actions); return row; }
    if (!server) {
      actions.append(button('dialog-action', '添加', async control => {
        const result = await run(control, () => api.connector('mcp.catalog.attach', { catalogId: item.id }), '已添加连接器。');
        if (result) { entries = await api.connector('mcp.catalog.list'); paint(); }
      }));
    } else if (connected) {
      actions.append(button('dialog-action', '发现工具', async control => {
        const tools = await run(control, () => api.connector('mcp.tools.list', { id: server.id }));
        if (tools) showTools(row, tools);
      }), button('text-button danger', '断开', async control => {
        const result = await run(control, () => api.connector('mcp.link.disconnect', { id: server.id }), '已断开连接。');
        if (result) { entries = await api.connector('mcp.catalog.list'); paint(); }
      }));
    } else {
      actions.append(button('dialog-action primary', item.auth === 'oauth' ? '关联' : '连接', async control => {
        const result = await run(control, () => api.connector('mcp.link.start', { id: server.id }));
        if (result?.status === 'awaiting_authorization') {
          await api.connector('mcp.link.open', { id: server.id }).catch(() => {});
          state.textContent = '等待浏览器授权';
          return poll(item.id, state);
        }
        if (result) { entries = await api.connector('mcp.catalog.list'); paint(); }
      }), button('text-button danger', '移除', async control => {
        const result = await run(control, () => api.connector('mcp.server.remove', { id: server.id }), '已移除连接器。');
        if (result) { entries = await api.connector('mcp.catalog.list'); paint(); }
      }));
    }
    row.append(actions);
    return row;
  }
  async function poll(id, state) {
    for (let i = 0; i < 60; i++) {
      await new Promise(resolve => setTimeout(resolve, 500));
      const item = entries.find(entry => entry.id === id);
      if (!item?.server) return;
      const result = await api.connector('mcp.link.status', { id: item.server.id }).catch(() => null);
      if (result?.status === 'connected') { entries = await api.connector('mcp.catalog.list'); paint(); return; }
      if (result?.status === 'failed' || result?.status === 'disconnected') { state.textContent = result.message || '关联失败'; return; }
    }
  }
  function showTools(row, tools) {
    row.querySelector('.catalog-tools')?.remove();
    const output = element('div', 'catalog-tools');
    if (!tools.length) output.append(element('p', 'settings-hint', '该服务没有可用工具。'));
    for (const tool of tools) output.append(element('div', 'catalog-tool', tool.name + (tool.description ? ' · ' + tool.description : '')));
    row.append(output);
  }
  search.addEventListener('input', paint);
  category.addEventListener('change', paint);
  paint();
  return node;
}
