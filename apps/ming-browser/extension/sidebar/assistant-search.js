"use strict";

(() => {
  const id = value => document.getElementById(value);
  const input = id("question");
  const send = id("assistant-search");
  const external = id("browser-search");
  const status = id("assistant-search-status");
  const list = id("assistant-search-results");
  const answer = id("assistant-search-answer");
  const errors = {
    auth: "请先在设置 → Ming 账户登录。",
    denied: "搜索未获准。请检查设置 → Ming 账户 → 应用与云服务中的若蘅搜索偏好及账户权限。",
    quota: "搜索额度或请求频率达到上限。",
    service_unavailable: "系统搜索服务暂不可用。可改用「在浏览器搜索」。",
    bad_request: "请输入有效的搜索词。",
  };
  let requestId = 0;
  function query() {
    const value = input.value.trim();
    if (!value || Array.from(value).length > 500 || /[\p{Cc}\p{Cf}]/u.test(value)) {
      status.textContent = "请先在对话框输入不超过 500 字的搜索词。";
      input.focus();
      return null;
    }
    return value;
  }
  function clear() {
    requestId++;
    list.replaceChildren();
    answer.textContent = status.textContent = "";
    send.disabled = false;
  }
  input.addEventListener("input", clear);
  browser.tabs.onActivated.addListener(clear);
  browser.tabs.onUpdated.addListener((id, change) => {
    // Restrict stale result handling to this sidebar's active tab.
    if (!change.url && change.status !== "loading") return;
    const at = requestId;
    browser.tabs.query({active: true, currentWindow: true}).then(([tab]) => {
      if (tab?.id === id && at === requestId) clear();
    }).catch(() => {});
  });
  external.addEventListener("click", async () => {
    const text = query();
    if (!text) return;
    try {
      await browser.search.query({text, disposition: "NEW_TAB"});
    } catch {
      status.textContent = "没有打开搜索结果，请直接用地址栏搜索。";
    }
  });
  send.addEventListener("click", async () => {
    const text = query();
    if (!text) return;
    clear();
    const current = requestId;
    send.disabled = true;
    status.textContent = "正在用 Scallion 搜索…";
    try {
      // No page data, selection, screenshot, cookie, or chat history is sent.
      const result = await browser.runtime.sendNativeMessage("os.ming.browser", {type: "search", query: text});
      if (current !== requestId) return;
      if (!result?.ok) {
        status.textContent = Object.hasOwn(errors, result?.error) ? errors[result.error] : "搜索未完成，请稍后重试。";
        return;
      }
      for (const row of (Array.isArray(result.results) ? result.results : []).slice(0, 8)) {
        let url;
        try { url = new URL(row.url); } catch { continue; }
        if (!["https:", "http:"].includes(url.protocol) || url.username || url.password) continue;
        const item = document.createElement("li");
        const link = document.createElement("a");
        link.href = url.href;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.textContent = row.title || url.hostname;
        const excerpt = document.createElement("small");
        excerpt.textContent = row.snippet || "";
        item.append(link, excerpt);
        list.append(item);
      }
      answer.textContent = list.children.length && typeof result.answer === "string" ? result.answer : "";
      status.textContent = list.children.length ? "搜索完成。可打开下列来源核对。" : "没有找到可显示的来源。";
    } catch {
      if (current === requestId) status.textContent = errors.service_unavailable;
    } finally {
      if (current === requestId) send.disabled = false;
    }
  });
})();
