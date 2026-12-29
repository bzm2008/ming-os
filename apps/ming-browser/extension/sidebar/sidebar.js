"use strict";

const byId = id => document.getElementById(id);
const conversation = byId("conversation");
const examples = byId("examples");
const statusText = byId("status");
const question = byId("question");
const screenshot = byId("screenshot");
const fields = byId("fields");
const send = byId("send");
const cancel = byId("cancel");
const close = byId("close");
const readSelection = byId("read-selection");
const clearSelection = byId("clear-selection");
const PHASE_TEXT = Object.freeze({
  reading: "正在读取页面…",
  thinking: "正在思考…",
  streaming: "流式输出中…",
  fallback: "正在思考…（一次性返回）",
  arranging: "正在整理结果…"
});
const ERROR_TEXT = Object.freeze({
  service_unavailable: "AI 服务还没启动，稍等一下再试",
  offline: "网络好像断了，检查一下再试",
  timeout: "等太久了，重试一下",
  chat_unavailable: "站点暂未提供桌面聊天。没有切换至其他收费接口。",
  billing_blocked: "当前没有可用套餐或免费资格。未使用按量余额。",
  denied: "请在 Ming 账户检查若蘅的云服务权限。",
  conflict: "资格已变化或此请求已处理。请核对用量，系统没有重发。",
  text_only: "桌面聊天仅支持纯文字，请取消附加截图。",
  auth: "请先在设置中登录 Ming 账户。",
  quota: "当前额度或请求频率已达到上限。",
  server: "AI 服务暂时出问题，稍后再试",
  bad_request: "这次请求发错了，换个说法试试",
  local_text_only: "本机测试模型只支持文字，请取消附加截图再发送。",
  local_config: "本机测试模型的端口或名称无效。",
  page_unreadable: "这个页面不让读，换个网页试试",
  selection_empty: "请先在网页上选中一段文字。",
  page_changed: "网页已切换，请重新提问。",
  screenshot: "截图失败。请重试，或去掉截图再发送。",
  request_failed: "这次没能得到回答，请再试一次。"
});
let windowId;
let tabId;
let generation = 0;
let thread = [];
let documentId;
let pending;
let activeRequest;
let selection;
let selectionRead;
let resetRewrite = () => {};

function setStatus(text = "", state = "idle") {
  statusText.dataset.state = state;
  statusText.textContent = text;
}

function updateControls() {
  send.disabled = readSelection.disabled = Boolean(activeRequest || selectionRead);
  clearSelection.disabled = Boolean(activeRequest || selectionRead);
  cancel.hidden = !activeRequest;
}

function setSelection(value) {
  selection = value;
  byId("selection-preview").hidden = !selection;
  byId("selection-text").textContent = selection?.text ?? "";
  byId("selection-truncated").hidden = !selection?.truncated;
  screenshot.disabled = fields.disabled = Boolean(selection);
  if (selection) screenshot.checked = fields.checked = false;
}

function finishRequest() {
  const request = activeRequest;
  activeRequest = undefined;
  const cancelHadFocus = document.activeElement === cancel;
  request?.port?.disconnect();
  if (request?.draft) {
    for (const item of request.draft) item.remove();
    examples.hidden = conversation.children.length > 0;
  }
  updateControls();
  if (cancelHadFocus) send.focus();
}

function showError(code) {
  finishRequest();
  setStatus(Object.hasOwn(ERROR_TEXT, code) ? ERROR_TEXT[code] : ERROR_TEXT.request_failed, "error");
}

function cancelRequest() {
  if (!activeRequest) return;
  finishRequest();
  setStatus("已取消请求。");
}

function closeSidebar() {
  resetRewrite();
  browser.sidebarAction.close().catch(() => close.focus());
  cancelRequest();
}

function clearSuggestion() {
  pending = undefined;
  byId("suggestion").hidden = true;
  byId("proposal").textContent = "";
}

function reset() {
  resetRewrite();
  generation++;
  selectionRead = undefined;
  setSelection();
  finishRequest();
  documentId = undefined;
  thread = [];
  conversation.replaceChildren();
  examples.hidden = false;
  question.value = "";
  screenshot.checked = fields.checked = false;
  clearSuggestion();
  setStatus();
}

function addMessage(role, text) {
  const item = document.createElement("li");
  const label = document.createElement("strong");
  item.dataset.role = role;
  label.textContent = role === "user" ? "你" : "若蘅";
  const body = document.createTextNode(text);
  item.append(label, body);
  conversation.append(item);
  return {item, body, label};
}

const ready = (async () => {
  windowId = (await browser.windows.getCurrent()).id;
  const [tab] = await browser.tabs.query({active: true, windowId});
  tabId = tab?.id;
})();

browser.tabs.onActivated.addListener(info => {
  if (info.windowId !== windowId) return;
  tabId = info.tabId;
  reset();
});
browser.tabs.onUpdated.addListener((updatedId, change) => {
  if (updatedId === tabId && (change.status === "loading" || change.url)) reset();
});

examples.addEventListener("click", event => {
  const example = event.target.closest("button[data-question]");
  if (!example || send.disabled) return;
  question.value = example.dataset.question;
  question.focus();
});

readSelection.addEventListener("click", async () => {
  if (activeRequest || selectionRead) return;
  const attempt = {};
  selectionRead = attempt;
  updateControls();
  try {
    await ready;
    if (selectionRead !== attempt) return;
    const selected = await browser.runtime.sendMessage({type: "read-selection", windowId, tabId});
    if (selectionRead !== attempt) return;
    setSelection(selected?.text ? selected : undefined);
    const error = selected?.error ?? (!selection ? "selection_empty" : undefined);
    if (error) showError(error);
    else setStatus(selection.truncated ? "已选中文字，前 2000 个字符已保留。" : "已选中文字。");
  } catch {
    if (selectionRead === attempt) {
      setSelection();
      showError("page_unreadable");
    }
  } finally {
    if (selectionRead === attempt) {
      selectionRead = undefined;
      updateControls();
      if (selection) question.focus();
      else readSelection.focus();
    }
  }
});

clearSelection.addEventListener("click", () => {
  setSelection();
  setStatus();
  question.focus();
});

function arrangeResult(request, result, text) {
  setStatus(PHASE_TEXT.arranging, "arranging");
  requestAnimationFrame(() => requestAnimationFrame(() => {
    if (activeRequest !== request) return;
    if (!result.selection && documentId !== result.documentId) {
      thread = [];
      if (request.draft) {
        while (conversation.firstElementChild !== request.draft[0]) conversation.firstElementChild.remove();
      } else {
        conversation.replaceChildren();
      }
    }
    if (!result.selection) documentId = result.documentId;
    let label;
    if (request.draft) {
      if (request.body.data !== result.answer) request.body.data = result.answer;
      label = request.label;
      request.draft = undefined;
    } else if (result.answer || !result.partial) {
      addMessage("user", text);
      label = addMessage("assistant", result.answer).label;
    }
    if (label && result.partial) label.textContent = "若蘅 · 部分结果";
    examples.hidden = conversation.children.length > 0;
    while (conversation.children.length > 20) conversation.firstElementChild.remove();
    if (!result.partial) {
      if (!result.selection) {
        thread = [...thread, {role: "user", text}, {role: "assistant", text: result.answer}].slice(-4);
      } else setSelection();
      if (question.value.trim() === text) question.value = "";
    }
    if (result.suggestion && !result.partial) {
      const {label, index, value} = result.suggestion;
      pending = {type: "fill", windowId, tabId: result.tabId, id: result.id, index, value};
      byId("proposal").textContent = `字段：${label}\n建议内容：${value}`;
      byId("suggestion").hidden = false;
    }
    finishRequest();
    if (result.partial) setStatus("部分结果：回答未收完整，可以重试。", "partial");
    else setStatus("回答已就绪。", "success");
  }));
}

byId("chat").addEventListener("submit", async event => {
  event.preventDefault();
  const text = question.value.trim();
  if (!text || activeRequest || selectionRead) return;
  const request = {};
  activeRequest = request;
  const sendHadFocus = document.activeElement === send;
  updateControls();
  if (sendHadFocus) cancel.focus();
  clearSuggestion();
  setStatus(PHASE_TEXT.reading, "reading");
  const requestedTab = tabId;
  const message = selection ? {type: "ask", question: text, selection: {id: selection.id, text: selection.text}} :
    {type: "ask", question: text, includeScreenshot: screenshot.checked,
      includeFields: fields.checked, history: thread, documentId};
  screenshot.checked = fields.checked = false;
  try {
    await ready;
    if (activeRequest !== request) return;
    const port = browser.runtime.connect({name: "ming-ai-chat"});
    request.port = port;
    port.onDisconnect.addListener(() => {
      request.port = undefined;
      if (activeRequest === request && !request.receivedResult) showError("service_unavailable");
    });
    port.onMessage.addListener(({type, phase, result, text: delta}) => {
      if (activeRequest !== request || request.receivedResult) return;
      if (type === "phase" && phase === "thinking") {
        setStatus(PHASE_TEXT.thinking, "thinking");
      } else if (type === "phase" && phase === "fallback") {
        setStatus(PHASE_TEXT.fallback, "fallback");
      } else if (type === "delta" && typeof delta === "string" && delta) {
        if (!request.draft) {
          examples.hidden = true;
          const user = addMessage("user", text);
          const assistant = addMessage("assistant", "");
          request.draft = [user.item, assistant.item];
          request.body = assistant.body;
          request.label = assistant.label;
          setStatus(PHASE_TEXT.streaming, "streaming");
        }
        request.body.appendData(delta);
      } else if (type === "result") {
        request.receivedResult = true;
        if (typeof result?.answer === "string") arrangeResult(request, result, text);
        else showError(result?.error);
      }
    });
    port.postMessage({...message, windowId, tabId: requestedTab ?? tabId});
  } catch {
    if (activeRequest === request) showError("service_unavailable");
  }
});

cancel.addEventListener("click", cancelRequest);
close.addEventListener("click", closeSidebar);
document.addEventListener("keydown", event => {
  if (event.key === "Escape" && !event.isComposing && !event.defaultPrevented) closeSidebar();
});

byId("dismiss").addEventListener("click", () => {
  clearSuggestion();
  question.focus();
  setStatus("已取消填写。");
});
byId("apply").addEventListener("click", async () => {
  if (!pending) return;
  const action = pending;
  const requestGeneration = generation;
  clearSuggestion();
  question.focus();
  try {
    const result = await browser.runtime.sendMessage(action);
    if (requestGeneration === generation) {
      setStatus(result.ok ? "已填写。请在网页上核对。" : result.error, result.ok ? "success" : "error");
    }
  } catch {
    if (requestGeneration === generation) setStatus("填写失败，请重新提问。", "error");
  }
});


// The rewrite draft is independent of chat and never enters conversation history.
(() => {
  function make(tag, attributes, ...children) {
    const node = document.createElement(tag);
    for (const [name, value] of Object.entries(attributes)) {
      if (name === "text") node.textContent = value;
      else node.setAttribute(name, value);
    }
    node.append(...children);
    return node;
  }

  const cardTitle = make("h2", {id: "rewrite-title", text: "改写网页输入框"});
  const capture = make("button", {id: "rewrite-capture", type: "button", text: "预览当前选区"});
  const target = make("p", {id: "rewrite-target"});
  const source = make("blockquote", {id: "rewrite-source", class: "citation-source", tabindex: "0", "aria-label": "待发送的选中文字"});
  const goal = make("textarea", {id: "rewrite-goal", rows: "2", maxlength: "500"});
  const generate = make("button", {id: "rewrite-generate", type: "button", text: "发送并生成改写预览"});
  const confirm = make("button", {id: "rewrite-confirm", type: "button", text: "确认替换选区"});
  const discard = make("button", {id: "rewrite-discard", type: "button", text: "取消"});
  const revised = make("blockquote", {id: "rewrite-revised", class: "citation-source", tabindex: "0", "aria-label": "改写后的文字"});
  const action = make("div", {class: "actions"}, generate, discard);
  const result = make("div", {id: "rewrite-result"},
    make("h3", {text: "改写预览"}), revised, confirm);
  const details = make("div", {id: "rewrite-details"}, target, source,
    make("label", {for: "rewrite-goal", text: "改写要求"}), goal,
    make("p", {text: "点「发送」后，仅将这段选中文字和要求交给系统 AI 服务。请勿发送私人资料。"}),
    action, result);
  const state = make("p", {id: "rewrite-status", role: "status", "aria-atomic": "true"});
  const card = make("section", {class: "card citation-card", "aria-labelledby": "rewrite-title"}, cardTitle,
    make("p", {text: "在网页的普通输入框里选一段文字。先预览，再决定是否发送和替换；不会代你提交表单。"}),
    capture, details, state);
  byId("chat").before(card);
  details.hidden = result.hidden = true;

  const errors = Object.freeze({
    rewrite_field: "请在当前网页的普通、非敏感文本框内选中文字。不支持密码、验证框、复杂编辑器或 iframe。",
    rewrite_select: "请先在网页输入框中选中要改写的一段文字。",
    rewrite_limit: "选区最多 1200 字符。请选择更短的文字。",
    rewrite_stale: "页面、输入框内容或选区已变化。未替换，请重新选中。",
    rewrite_unchanged: "模型返回了原文，没有替换。请给出更具体的要求，如「压缩成一句标题」。",
    rewrite_format: "AI 返回的改写不符合文本框格式或长度限制。未替换。",
    rewrite_not_retained: "网页没有保留此次改写，请核对输入框内容。",
    page_unreadable: "无法读取当前页。请在工具栏点击 AI 入口授权当前页。",
  });
  let version = 0;
  let selected;
  let replacement;
  let inFlight;
  function clear(message = "") {
    version++;
    const request = inFlight;
    inFlight = undefined;
    request?.disconnect();
    const previous = selected;
    selected = replacement = undefined;
    if (previous) {
      const {windowId, tabId, id} = previous;
      browser.runtime.sendMessage({type: "clear-rewrite", windowId, tabId, id}).catch(() => {});
    }
    target.textContent = source.textContent = revised.textContent = goal.value = "";
    details.hidden = result.hidden = true;
    capture.disabled = generate.disabled = goal.disabled = confirm.disabled = discard.disabled = false;
    state.textContent = message;
  }
  resetRewrite = clear;

  function error(code) {
    clear(Object.hasOwn(errors, code) ? errors[code] :
      Object.hasOwn(ERROR_TEXT, code) ? ERROR_TEXT[code] : ERROR_TEXT.request_failed);
    capture.focus();
  }

  capture.addEventListener("click", async () => {
    clear();
    const attempt = version;
    capture.disabled = true;
    state.textContent = "正在本地预览…";
    try {
      await ready;
      if (attempt !== version) return;
      const context = {windowId, tabId};
      const answer = await browser.runtime.sendMessage({type: "read-rewrite", ...context});
      if (attempt !== version) return;
      if (!answer?.id || typeof answer.text !== "string") return error(answer?.error);
      selected = {...context, id: answer.id};
      target.textContent = "目标：" + answer.label;
      source.textContent = answer.text;
      goal.value = "写得更清楚、更简洁，保留原来的意思。";
      details.hidden = false;
      state.textContent = "已在本机预览，尚未发送给 AI。";
      goal.focus();
    } catch {
      if (attempt === version) error("page_unreadable");
    } finally {
      if (attempt === version) capture.disabled = false;
    }
  });

  discard.addEventListener("click", () => {
    clear("已取消，未替换网页文字。");
    capture.focus();
  });

  generate.addEventListener("click", () => {
    if (!selected || inFlight || result.hidden === false) return;
    const instruction = goal.value.trim();
    if (!instruction) {
      state.textContent = "请输入改写要求。";
      goal.focus();
      return;
    }
    const attempt = version;
    generate.disabled = goal.disabled = capture.disabled = true;
    state.textContent = "正在请求改写，原文未改动…";
    discard.focus();
    try {
      const port = browser.runtime.connect({name: "ming-ai-rewrite"});
      inFlight = port;
      port.onDisconnect.addListener(() => {
        if (inFlight === port && attempt === version) {
          inFlight = undefined;
          error("service_unavailable");
        }
      });
      port.onMessage.addListener(({type, result: reply}) => {
        if (inFlight !== port || attempt !== version || type !== "result") return;
        inFlight = undefined;
        port.disconnect();
        if (typeof reply?.replacement !== "string") return error(reply?.error);
        replacement = reply.replacement;
        revised.textContent = replacement;
        result.hidden = false;
        state.textContent = "核对原文和改写后再确认。原文尚未改动；网页若有自动保存设置，仍以网站自身行为为准。";
        confirm.focus();
      });
      port.postMessage({type: "rewrite", ...selected, goal: instruction});
    } catch {
      if (attempt === version) error("service_unavailable");
    }
  });

  confirm.addEventListener("click", async () => {
    if (!selected || !replacement || confirm.disabled) return;
    const attempt = version;
    confirm.disabled = discard.disabled = true;
    state.textContent = "正在核对页面和选区…";
    try {
      const reply = await browser.runtime.sendMessage({type: "apply-rewrite", ...selected, replacement});
      if (attempt !== version) return;
      if (!reply?.ok) return error(reply?.error);
      clear("已替换所选文字，未代为提交。请在网页中核对。");
      capture.focus();
    } catch {
      if (attempt === version) error("rewrite_stale");
    } finally {
      discard.disabled = false;
    }
  });
})();
