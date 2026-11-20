"use strict";

const byId = id => document.getElementById(id);
const conversation = byId("conversation");
const examples = byId("examples");
const statusText = byId("status");
const question = byId("question");
const screenshot = byId("screenshot");
const fields = byId("fields");
const send = byId("send");
let windowId;
let tabId;
let generation = 0;
let thread = [];
let documentId;
let pending;

function setStatus(text = "", state = "") {
  statusText.dataset.state = state;
  statusText.textContent = text;
}

function setBusy(busy) {
  send.disabled = busy;
  send.textContent = busy ? "正在发送…" : "发送问题";
}

function clearSuggestion() {
  pending = undefined;
  byId("suggestion").hidden = true;
  byId("proposal").textContent = "";
}

function reset() {
  generation++;
  documentId = undefined;
  thread = [];
  conversation.replaceChildren();
  examples.hidden = false;
  question.value = "";
  screenshot.checked = fields.checked = false;
  clearSuggestion();
  setBusy(false);
  setStatus();
}

function addMessage(role, text) {
  const item = document.createElement("li");
  const label = document.createElement("strong");
  item.dataset.role = role;
  label.textContent = role === "user" ? "你" : "Ming AI";
  item.append(label, document.createTextNode(text));
  conversation.append(item);
  if (conversation.children.length > 20) conversation.firstElementChild.remove();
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

byId("chat").addEventListener("submit", async event => {
  event.preventDefault();
  const text = question.value.trim();
  if (!text || send.disabled) return;
  setBusy(true);
  clearSuggestion();
  setStatus("正在分析网页，请稍候。", "pending");
  const requestGeneration = generation;
  const requestedTab = tabId;
  const message = {type: "ask", question: text, includeScreenshot: screenshot.checked,
    includeFields: fields.checked, history: thread, documentId};
  screenshot.checked = fields.checked = false;
  try {
    await ready;
    if (requestGeneration !== generation) return;
    const result = await browser.runtime.sendMessage({...message, windowId, tabId: requestedTab ?? tabId});
    if (requestGeneration !== generation) return;
    if (result.error) {
      setStatus(result.error, "error");
      return;
    }
    if (documentId !== result.documentId) {
      thread = [];
      conversation.replaceChildren();
    }
    documentId = result.documentId;
    examples.hidden = true;
    addMessage("user", text);
    addMessage("assistant", result.answer);
    thread = [...thread, {role: "user", text}, {role: "assistant", text: result.answer}].slice(-4);
    if (question.value.trim() === text) question.value = "";
    if (result.suggestion) {
      const {label, index, value} = result.suggestion;
      pending = {type: "fill", windowId, tabId: result.tabId, id: result.id, index, value};
      byId("proposal").textContent = `字段：${label}\n建议内容：${value}`;
      byId("suggestion").hidden = false;
    }
    setStatus("回答已就绪。", "success");
  } catch {
    if (requestGeneration === generation) setStatus("Ming AI 请求失败，请重试。", "error");
  } finally {
    if (requestGeneration === generation) setBusy(false);
  }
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
