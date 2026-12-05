"use strict";

function bookmarkRows(items) {
  const urls = new Set();
  const rows = [];
  for (const item of items) {
    if (!item?.url || typeof item.url !== "string") continue;
    try {
      const url = new URL(item.url);
      if (!["http:", "https:"].includes(url.protocol) || !url.hostname ||
          url.username || url.password || urls.has(url.href)) continue;
      const title = typeof item.title === "string" ? item.title.replace(/[\p{Cc}\p{Cf}]/gu, "").trim() : "";
      urls.add(url.href);
      rows.push({url: url.href, host: url.hostname, title: title.slice(0, 240) || url.hostname});
      if (rows.length === 8) break;
    } catch {}
  }
  return rows;
}

function initPersonalBookmarks(api, doc) {
  if (!api?.permissions?.request) return;
  const permission = {permissions: ["bookmarks"]};
  const list = doc.getElementById("favorites-list");
  const note = doc.getElementById("favorites-note");
  const status = doc.getElementById("favorites-status");
  const connect = doc.getElementById("favorites-connect");
  const hide = doc.getElementById("favorites-hide");
  let version = 0;
  let bookmarkEvents = [];

  function watchBookmarks(enabled) {
    if (!enabled) {
      // A revoked permission may make retained WebExtension event objects unusable.
      const previous = bookmarkEvents;
      bookmarkEvents = [];
      for (const event of previous) {
        try { event.removeListener(changed); } catch {}
      }
    } else if (!bookmarkEvents.length) {
      bookmarkEvents = ["onCreated", "onRemoved", "onChanged", "onImportEnded"]
        .map(name => api.bookmarks?.[name]).filter(Boolean);
      for (const event of bookmarkEvents) event.addListener(changed);
    }
  }

  function disconnected() {
    list.replaceChildren();
    list.hidden = true;
    connect.hidden = false;
    hide.hidden = true;
    note.textContent = "允许后显示最近收藏的网站。书签只在本机读取，不会发送给 AI。";
    watchBookmarks(false);
  }

  function render(rows) {
    const hadFocus = list.contains(doc.activeElement);
    const alive = new Map(rows.map(row => [row.url, row]));
    const links = Array.from(list.querySelectorAll("a"));
    const focusedUrl = links.includes(doc.activeElement) ? doc.activeElement.href : "";
    const children = rows.map(row => {
      const li = doc.createElement("li");
      const a = doc.createElement("a");
      const badge = doc.createElement("span");
      const label = doc.createElement("span");
      const host = doc.createElement("small");
      a.href = row.url;
      badge.className = "badge teal";
      badge.textContent = "★";
      badge.setAttribute("aria-hidden", "true");
      label.className = "bookmark-label";
      host.textContent = row.host;
      label.append(row.title, host);
      a.append(badge, label);
      li.append(a);
      return li;
    });
    list.replaceChildren(...children);
    list.hidden = !rows.length;
    note.textContent = rows.length
      ? "最近收藏的网站。可在浏览器的书签管理器里编辑。"
      : "还没有可显示的网页书签。在想收藏的网页按 Ctrl+D，即可添加。";
    if (hadFocus) {
      if (alive.has(focusedUrl)) Array.from(list.querySelectorAll("a")).find(a => a.href === focusedUrl)?.focus();
      else hide.focus();
    }
  }

  async function refresh() {
    const ticket = ++version;
    try {
      const granted = await api.permissions.contains(permission);
      if (ticket !== version) return;
      if (!granted) return disconnected();
      hide.hidden = false;
      connect.hidden = true;
      watchBookmarks(true);
      const result = await api.bookmarks.getRecent(40);
      if (ticket === version) render(bookmarkRows(result));
    } catch {
      if (ticket !== version) return;
      if (hide.hidden) disconnected();
      else {
        list.replaceChildren();
        list.hidden = true;
      }
      note.textContent = "暂时不能读取浏览器书签，请稍后重试。";
    }
  }
  const changed = () => void refresh();
  const permissionChanged = change => {
    if (change.permissions?.includes("bookmarks")) changed();
  };

  connect.addEventListener("click", async () => {
    try {
      // Firefox requires request() in the trusted button gesture.
      if (!await api.permissions.request(permission)) {
        status.textContent = "未开启个人收藏。";
        return;
      }
      await refresh();
      if (!hide.hidden) {
        status.textContent = "个人收藏已开启。";
        hide.focus();
      }
    } catch {
      status.textContent = "未能取得书签权限，未读取收藏。";
    }
  });
  hide.addEventListener("click", async () => {
    try {
      const removed = await api.permissions.remove(permission);
      if (!removed && await api.permissions.contains(permission)) {
        status.textContent = "未能撤回书签权限，请在扩展的权限设置中重试。";
        return;
      }
      await refresh();
      status.textContent = "个人收藏已隐藏，原书签未删除。";
      connect.focus();
    } catch {
      status.textContent = "暂时不能隐藏收藏，请重试。";
    }
  });
  api.permissions.onAdded.addListener(permissionChanged);
  api.permissions.onRemoved.addListener(permissionChanged);
  changed();
}

if (typeof module !== "undefined") module.exports = {bookmarkRows, initPersonalBookmarks};
if (typeof location !== "undefined" && location.protocol === "moz-extension:") {
  initPersonalBookmarks(globalThis.browser, document);
}
