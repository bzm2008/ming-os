import { element, button, messageOf } from './dom.mjs';

const categories = ['全部', '金融', '办公与知识', '搜索与资讯', '开发', '设计'];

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
    header.append(element('strong', '', item.name), element('span', 'catalog-category-label', item.category));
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
