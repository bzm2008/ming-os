"use strict";

(() => {
  const el = id => document.getElementById(id);
  const preview = el("citation-preview");
  const tea = el("citation-open-tea");
  const review = el("citation-review");
  const source = el("citation-source");
  const quote = el("citation-quote");
  const status = el("citation-status");
  const truncated = el("citation-truncated");
  const copy = el("citation-copy");
  const save = el("citation-save");
  const workflow = el("citation-workflow");
  const messages = Object.freeze({
    selection_empty: "请先在网页中框选一段文字。",
    selection_sensitive: "请离开输入框或编辑区，再框选公开的网页文字。",
    citation_unavailable: "只支持生成普通 HTTPS 网页的引用。",
    page_unreadable: "请在浏览器工具栏点击「若蘅」，授权当前网页。",
    page_changed: "网页已切换，请重新预览。"
  });
  let record;
  let generation = 0;
  let activeTab;
  let windowId;
  const ready = browser.windows.getCurrent().then(window => { windowId = window.id; });

  function clear(message = "") {
    generation++;
    record = undefined;
    source.textContent = quote.textContent = "";
    review.hidden = true;
    preview.disabled = false;
    status.textContent = message;
  }
  browser.tabs.onActivated.addListener(info => {
    if (info.windowId === windowId) clear();
  });
  browser.tabs.onUpdated.addListener((id, changes) => {
    if (id === activeTab && (changes.status === "loading" || changes.url)) clear();
  });

  preview.addEventListener("click", async () => {
    clear();
    const attempt = generation;
    preview.disabled = true;
    status.textContent = "正在预览…";
    try {
      await ready;
      const [tab] = await browser.tabs.query({active: true, windowId});
      if (attempt !== generation) return;
      activeTab = tab?.id;
      if (!Number.isInteger(activeTab)) return clear(messages.page_unreadable);
      const result = await browser.runtime.sendMessage({type: "read-citation", windowId, tabId: activeTab});
      if (attempt !== generation) return;
      if (!result?.record) return clear(Object.hasOwn(messages, result?.error) ?
        messages[result.error] : messages.page_unreadable);
      record = result.record;
      source.textContent = `${record.source.title}\n${record.source.url}`;
      quote.textContent = record.quote.text;
      truncated.hidden = !record.quote.truncated;
      review.hidden = false;
      status.textContent = "核对后可交给本机铭荼、复制或导出。不会自动联网或写入文档。";
      copy.focus();
    } catch {
      if (attempt === generation) clear(messages.page_unreadable);
    } finally {
      if (attempt === generation) preview.disabled = false;
    }
  });

  tea?.addEventListener("click", async () => {
    if (tea.disabled) return;
    tea.disabled = true;
    const attempt = generation;
    try {
      await ready;
      const reply = await browser.runtime.sendMessage({type: "open-ming-tea", windowId});
      if (attempt !== generation) return;
      status.textContent = reply?.ok ? "已请求打开铭荼。没有发送网页内容；可手动粘贴已复制的引用。" :
        reply?.error === "not_installed" ? "未找到已安装的铭荼。可先复制或导出引用。" :
          "暂时打不开铭荼。可先复制或导出引用。";
    } catch {
      if (attempt === generation) status.textContent = "暂时打不开铭荼。";
    } finally {
      tea.disabled = false;
    }
  });
  workflow?.addEventListener("click", async event => {
    if (!event.isTrusted || !record || workflow.disabled) return;
    const attempt = generation;
    workflow.disabled = true;
    try {
      const result = await browser.runtime.sendMessage({
        type: "prepare-citation", windowId, tabId: activeTab, record
      });
      if (attempt !== generation) return;
      if (result?.ok) {
        clear("已请求铭荼在本机预览。请在铭荼中核对后另存。");
      } else if (result?.error === "page_changed") {
        clear("选区或来源已变化，请重新预览。");
      } else {
        status.textContent = "未能交给铭荼，请检查安装或改用导出引用。";
      }
    } catch {
      if (attempt === generation) status.textContent = "交接失败。可重新预览或导出引用。";
    } finally {
      workflow.disabled = false;
    }
  });
  copy.addEventListener("click", async () => {
    if (!record) return;
    const attempt = generation;
    const text = `${record.quote.text}\n\n出处：${record.source.title}\n${record.source.url}`;
    try {
      await navigator.clipboard.writeText(text);
      if (attempt === generation) status.textContent = "已复制，可粘贴到文档或对话。";
    } catch {
      if (attempt === generation) status.textContent = "剪贴板不可用，可以导出引用文件。";
    }
  });
  save.addEventListener("click", () => {
    if (!record) return;
    const data = new Blob([JSON.stringify(record, null, 2) + "\n"], {type: "application/json"});
    const url = URL.createObjectURL(data);
    try {
      const link = document.createElement("a");
      link.href = url;
      link.download = "ming-browser-citation.json";
      document.body.appendChild(link);
      try { link.click(); } finally { link.remove(); }
      status.textContent = "已发起导出，请在 Firefox 的保存提示或下载列表查看。";
    } finally {
      setTimeout(() => URL.revokeObjectURL(url), 30000);
    }
  });
  el("citation-clear").addEventListener("click", () => {
    clear("已取消引用。");
    preview.focus();
  });
})();
