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
  auth: "AI 服务没登录或密钥失效，需要重新配置",
  quota: "这个月的额度用完了",
  server: "AI 服务暂时出问题，稍后再试",
  bad_request: "这次请求发错了，换个说法试试",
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
  browser.sidebarAction.close().catch(() => close.focus());
  cancelRequest();
}

function clearSuggestion() {
  pending = undefined;
  byId("suggestion").hidden = true;
  byId("proposal").textContent = "";
}

function reset() {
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
  label.textContent = role === "user" ? "你" : "Ming AI";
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
    if (label && result.partial) label.textContent = "Ming AI · 部分结果";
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
