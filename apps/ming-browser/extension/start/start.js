"use strict";
const node = id => document.getElementById(id);
const form = node("search-form");
const query = node("query");
const feedback = node("search-status");
const nativeSearch = globalThis.browser?.search?.query;
const localExtension = location.protocol === "moz-extension:";
const controls = /[\p{Cc}\p{Cf}]/u;

form.addEventListener("submit", async event => {
  const text = query.value.trim();
  if (!text || text.length > 256 || controls.test(text)) {
    event.preventDefault();
    feedback.textContent = "请输入不超过 256 个字符的关键词。";
    query.focus();
    return;
  }
  if (!localExtension) {
    query.value = text;
    return; // Normal form submission to the image fallback provider.
  }
  event.preventDefault();
  if (!nativeSearch) {
    feedback.textContent = "无法调用默认搜索引擎。请按 Ctrl+L 使用地址栏。";
    return;
  }
  const button = node("search-button");
  if (button.disabled) return;
  button.disabled = true;
  feedback.textContent = "正在打开搜索结果…";
  try {
    await browser.search.query({text, disposition: "CURRENT_TAB"});
  } catch {
    feedback.textContent = "搜不到结果？请按 Ctrl+L 使用浏览器地址栏。";
    button.disabled = false;
    query.focus();
  }
});

if (localExtension && globalThis.browser?.sidebarAction?.open) {
  const launch = node("open-ruoheng");
  launch.hidden = false;
  launch.addEventListener("click", () => {
    browser.sidebarAction.open().catch(() => {
      feedback.textContent = "没有打开若蘅，请从浏览器工具栏点击若蘅图标。";
    });
  });
}

if (!localExtension && location.protocol === "file:") {
  document.querySelector(".offline-ruoheng").hidden = false;
  node("offline-tip").hidden = false;
}

if (localExtension) {
  const key = "ming.start.sites.v1";
  const limit = 6;
  const toggle = node("toggle-edit");
  const addCard = node("site-add-card");
  const panel = node("edit-panel");
  const name = node("site-name");
  const url = node("site-url");
  const message = node("site-status");
  const list = node("sites");
  const defaults = Array.from(list.querySelectorAll("a"), a => a.href);
  const normalize = row => {
    if (!row || typeof row.title !== "string" || typeof row.url !== "string" ||
        row.url.length > 512 || controls.test(row.url)) return null;
    const title = row.title.trim();
    if (!title || title.length > 28 || controls.test(title)) return null;
    try {
      const target = new URL(row.url.trim());
      if (target.protocol !== "https:" || !target.hostname || target.username || target.password) return null;
      return {title, url: target.href};
    } catch {
      return null;
    }
  };
  const parseStored = raw => {
    if (!raw || raw.length > 6000) return [];
    try {
      const parsed = JSON.parse(raw);
      return Array.isArray(parsed) ? parsed.slice(0, limit).map(normalize).filter(Boolean) : [];
    } catch {
      return [];
    }
  };
  let userSites = [];
  try { userSites = parseStored(localStorage.getItem(key)); } catch {}
  const save = rows => {
    try {
      localStorage.setItem(key, JSON.stringify(rows));
      userSites = rows;
      return true;
    } catch {
      message.textContent = "浏览器暂时无法保存常用网站。现有入口未改变。";
      return false;
    }
  };
  const showPanel = open => {
    panel.hidden = !open;
    toggle.setAttribute("aria-expanded", String(open));
    (open ? name : toggle).focus();
  };
  const render = () => {
    list.querySelectorAll("[data-added]").forEach(item => item.remove());
    userSites.forEach(({title, url}, index) => {
      const li = document.createElement("li");
      li.dataset.added = "";
      const a = document.createElement("a");
      const badge = document.createElement("span");
      badge.className = "badge teal";
      badge.setAttribute("aria-hidden", "true");
      badge.textContent = Array.from(title)[0];
      a.href = url;
      a.append(badge, title);
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "remove";
      remove.textContent = "移除";
      remove.setAttribute("aria-label", "移除常用网站：" + title);
      remove.addEventListener("click", () => {
        if (!save(userSites.filter((_, i) => i !== index))) return;
        render();
        toggle.focus();
        message.textContent = "已移除 " + title;
      });
      li.append(a, remove);
      list.insertBefore(li, addCard);
    });
  };
  addCard.hidden = false;
  toggle.addEventListener("click", () => showPanel(panel.hidden));
  node("cancel-edit").addEventListener("click", () => showPanel(false));
  node("site-form").addEventListener("submit", event => {
    event.preventDefault();
    const row = normalize({title: name.value, url: url.value});
    if (!row) {
      message.textContent = "请填写网站名称和不带登录凭据的 HTTPS 地址。";
      return;
    }
    if (defaults.includes(row.url) || userSites.some(item => item.url === row.url)) {
      message.textContent = "这个网站已经在列表里。";
      return;
    }
    if (userSites.length >= limit) {
      message.textContent = "最多添加六个自定义网站。移除一个后再试。";
      return;
    }
    if (!save([...userSites, row])) return;
    render();
    event.currentTarget.reset();
    showPanel(false);
    message.textContent = "已添加 " + row.title;
  });
  window.addEventListener("storage", event => {
    if (event.key !== key && event.key !== null) return;
    const focusedShortcut = document.activeElement?.closest("[data-added]");
    userSites = parseStored(event.newValue);
    render();
    if (focusedShortcut) toggle.focus();
  });
  render();
}
