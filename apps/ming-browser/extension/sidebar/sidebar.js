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
const PHASE_TEXT = Object.freeze({
  reading: "正在读取页面…",
  thinking: "正在思考…",
  streaming: "流式输出中…",
  fallback: "正在思考…（一次性返回）",
  arranging: "正在整理结果…"
});
const ERROR_TEXT = Object.freeze({
  service_unavailable: "AI 服务还没启动，稍等一下再试",
  network: "网络好像断了，检查一下再试",
  page_unreadable: "这个页面不让读，换个网页试试",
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

function setStatus(text = "", state = "idle") {
  statusText.dataset.state = state;
  statusText.textContent = text;
}

function setBusy(busy) {
  send.disabled = busy;
  cancel.hidden = !busy;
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
  setBusy(false);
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
  return {item, body};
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

function arrangeResult(request, result, text) {
  setStatus(PHASE_TEXT.arranging, "arranging");
  requestAnimationFrame(() => requestAnimationFrame(() => {
    if (activeRequest !== request) return;
    if (documentId !== result.documentId) {
      thread = [];
      if (request.draft) {
        while (conversation.firstElementChild !== request.draft[0]) conversation.firstElementChild.remove();
      } else {
        conversation.replaceChildren();
      }
    }
    documentId = result.documentId;
    examples.hidden = true;
    if (request.draft) {
      if (request.body.data !== result.answer) request.body.data = result.answer;
      request.draft = undefined;
    } else {
      addMessage("user", text);
      addMessage("assistant", result.answer);
    }
    while (conversation.children.length > 20) conversation.firstElementChild.remove();
    thread = [...thread, {role: "user", text}, {role: "assistant", text: result.answer}].slice(-4);
    if (question.value.trim() === text) question.value = "";
    if (result.suggestion) {
      const {label, index, value} = result.suggestion;
      pending = {type: "fill", windowId, tabId: result.tabId, id: result.id, index, value};
      byId("proposal").textContent = `字段：${label}\n建议内容：${value}`;
      byId("suggestion").hidden = false;
    }
    finishRequest();
    setStatus("回答已就绪。", "success");
  }));
}

byId("chat").addEventListener("submit", async event => {
  event.preventDefault();
  const text = question.value.trim();
  if (!text || activeRequest) return;
  const request = {};
  activeRequest = request;
  const sendHadFocus = document.activeElement === send;
  setBusy(true);
  if (sendHadFocus) cancel.focus();
  clearSuggestion();
  setStatus(PHASE_TEXT.reading, "reading");
  const requestedTab = tabId;
  const message = {type: "ask", question: text, includeScreenshot: screenshot.checked,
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
