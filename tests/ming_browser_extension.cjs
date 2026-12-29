const assert = require("node:assert/strict");
const {webcrypto} = require("node:crypto");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const vm = require("node:vm");

const extension = process.argv[2];
const imageData = "data:image/jpeg;base64,YWJj";
const sidebar = "moz-extension://test/sidebar/index.html";
const requests = [];
const screenshotWindows = [];
let tabId = 17;
let authorized = true;
let replaceDuringCapture = false;
let hangPageScripts = false;
let finishPageScript;
let nativeAnswer = {ok: true, answer: "总结"};
let onNativeRequest;
let page;
let listener;
let connect;

function eventSlot() {
  let listener;
  return {addListener(callback) { listener = callback; }, emit(...args) { return listener?.(...args); }};
}

class Input {
  constructor(type, name, value = "") {
    this.type = type;
    this.name = name;
    this.value = value;
    this.autocomplete = "";
    this.maxLength = 100;
    this.isConnected = true;
    this.events = [];
  }
  get value() { return this.currentValue; }
  set value(value) { this.currentValue = value; }
  getAttribute() { return null; }
  getRootNode() { return this.root; }
  getClientRects() { return [1]; }
  matches() { return false; }
  closest() { return null; }
  dispatchEvent(event) { this.events.push(event.type); }
}

class Textarea extends Input {
  get value() { return super.value; }
  set value(value) { super.value = value; }
}

function newPage() {
  const field = new Input("text", "查询主题");
  const password = new Input("password", "password");
  const filled = new Input("text", "姓名", "Alice");
  const description = new Textarea("textarea", "简介");
  const location = {protocol: "https:", href: "https://example.com/article?secret=token#private"};
  const document = {
    title: "文章标题",
    body: {innerText: "文章正文"},
    querySelector: selector => selector.startsWith("meta") ? {content: "文章摘要"} : null,
    querySelectorAll: () => [field, password, filled]
  };
  for (const element of [field, password, filled, description]) element.root = document;
  document.activeElement = field;
  return vm.createContext({field, password, filled, description, document, location, URL, crypto: webcrypto, Event,
    setTimeout: (callback, ms) => setTimeout(callback, ms).unref(), clearTimeout,
    getSelection: () => ({toString: () => selectedText}),
    HTMLInputElement: Input, HTMLTextAreaElement: Textarea,
    getComputedStyle: () => ({visibility: "visible"})});
}

let selectedText = "";

async function setupBackground(timers = {setTimeout, clearTimeout}) {
  page = newPage();
  const browser = {
    runtime: {
      getURL: () => sidebar,
      onMessage: {addListener: callback => { listener = callback; }},
      onConnect: {addListener: callback => { connect = callback; }},
      sendNativeMessage: async (host, message) => {
        assert.equal(host, "os.ming.browser");
        assert.deepEqual(Object.keys(message), ["type"]);
        assert.equal(message.type, "open-ming-tea");
        return {ok: true};
      },
      connectNative: host => {
        assert.equal(host, "os.ming.browser");
        if (nativeAnswer instanceof Error) throw nativeAnswer;
        return {onMessage: eventSlot(), onDisconnect: eventSlot(), disconnected: false,
          disconnect() { this.disconnected = true; }, postMessage(message) {
          assert.equal(message.type, "stream");
          requests.push(message);
          if (onNativeRequest) onNativeRequest(this);
          else if (!nativeAnswer.ok) this.onMessage.emit({type: "error", code: nativeAnswer.error});
          else {
            this.onMessage.emit({type: "delta", seq: 1, text: nativeAnswer.answer});
            this.onMessage.emit({type: "done", delta_count: 1, char_count: Array.from(nativeAnswer.answer).length});
          }
        }};
      }
    },
    browserAction: {onClicked: {addListener() {}}},
    tabs: {
      query: async () => [{id: tabId, windowId: 2}],
      onActivated: {addListener() {}, removeListener() {}},
      executeScript: async (id, {code, file, frameId}) => {
        assert.equal(id, tabId);
        assert.equal(frameId, 0);
        if (hangPageScripts) return new Promise(resolve => { finishPageScript = resolve; });
        if (!authorized) throw Error("activeTab required");
        return [vm.runInContext(file ? readFileSync(join(extension, file), "utf8") : code, page)];
      },
      captureVisibleTab: async window => {
        screenshotWindows.push(window);
        if (replaceDuringCapture) page = newPage();
        return imageData;
      }
    }
  };
  class DecodedImage {
    width = 1200;
    height = 800;
    async decode() {}
  }
  const navigator = {onLine: true};
  const canvas = {getContext: () => ({drawImage() {}}), toDataURL: () => imageData};
  vm.runInNewContext(readFileSync(join(extension, "background.js"), "utf8"),
    {browser, navigator, Image: DecodedImage, document: {createElement: () => canvas}, ...timers});
  const ask = {type: "ask", windowId: 2, tabId, question: "帮我总结文章"};
  function askPort(name = "ming-ai-chat", source = sidebar) {
    const posted = [];
    const port = {name, sender: {url: source}, onMessage: eventSlot(),
      onDisconnect: eventSlot(), postMessage: payload => posted.push(payload)};
    connect(port);
    return {posted, port};
  }
  async function send(message) {
    if (message.type === "fill") return listener(message, {url: sidebar});
    const {posted, port} = askPort();
    await port.onMessage.emit(message);
    if (posted[0]?.type === "phase") assert.equal(posted[0].phase, "thinking");
    return posted.at(-1)?.result;
  }
  return {ask, askPort, send, navigator, canvas};
}

async function testPageScriptTimeout() {
  let timeout;
  let deadlines = 0;
  const timers = {
    setTimeout(callback, delay) {
      assert.equal(delay, 12000);
      deadlines++;
      timeout = callback;
      return 1;
    },
    clearTimeout(id) {
      if (id === 1) timeout = undefined;
    }
  };
  const {ask, askPort} = await setupBackground(timers);
  hangPageScripts = true;
  const {port, posted} = askPort();
  const processing = port.onMessage.emit(ask);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(typeof timeout, "function");
  timeout();
  await processing;
  hangPageScripts = false;
  assert.equal(posted.at(-1).result.error, "timeout");
  assert.equal(requests.length, 0, "a timed-out page read must not reach the model");
  assert.equal(timeout, undefined, "the page deadline must be cleared");
  finishPageScript([{}]);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(requests.length, 0, "a late page reply must not restart the timed-out request");

  // Page edits must wait for executeScript to settle, since it cannot be cancelled.
  const beforeEdit = deadlines;
  const editing = listener({type: "fill", windowId: 2, tabId, id: "test", index: 0, value: "text"}, {url: sidebar});
  await editing;
  assert.equal(deadlines, beforeEdit, "writes must not acquire a read deadline");
}

async function run() {
  await testPageScriptTimeout();
  const {ask, askPort, send, navigator, canvas} = await setupBackground();
  const foreignPort = {name: "ming-ai-chat", sender: {url: "https://example.com/"}, onMessage: eventSlot()};
  connect(foreignPort);
  assert.equal(foreignPort.onMessage.emit(ask), undefined);

  assert.equal(listener({type: "open-ming-tea", windowId: 2}, {url: "https://example.org/"}), undefined);
  assert.equal(listener({type: "open-ming-tea", windowId: 2, text: "private"}, {url: sidebar}), undefined);
  assert.equal((await listener({type: "open-ming-tea", windowId: 2}, {url: sidebar})).ok, true);
  navigator.onLine = false;
  assert.equal((await send(ask)).error, "offline");
  navigator.onLine = true;
  authorized = false;
  assert.equal((await send(ask)).error, "page_unreadable");
  authorized = true;
  assert.equal(requests.length, 0);

  const cite = {type: "read-citation", windowId: 2, tabId};
  selectedText = "只分享选中文字";
  assert.equal(listener(cite, {url: "https://example.com/"}), undefined);
  assert.equal((await listener({...cite, tabId: -1}, {url: sidebar})).error, "page_changed");
  authorized = false;
  assert.equal((await listener(cite, {url: sidebar})).error, "page_unreadable");
  authorized = true;
  const questionSelection = await listener({...cite, type: "read-selection"}, {url: sidebar});
  const citation = await listener(cite, {url: sidebar});
  assert.equal(citation.record.schema, "os.ming.browser.citation.v1");
  assert.equal(citation.record.source.url, "https://example.com/article");
  assert.equal(citation.record.source.title, "文章标题");
  assert.equal(citation.record.quote.text, selectedText);
  assert.equal(citation.record.quote.truncated, false);
  assert.equal(vm.runInContext(`globalThis.mingPage.matchesSelection(${JSON.stringify(questionSelection.id)})`, page), true);
  assert.doesNotMatch(JSON.stringify(citation), /secret|private|文章正文/);
  assert.equal(requests.length, 0);
  const sourceUrl = page.location.href;
  for (const url of ["http://example.com/", "https://127.0.0.1/", "https://private.lan/", "https://example.com:8443/"]) {
    page.location.href = url;
    assert.equal((await listener(cite, {url: sidebar})).error, "citation_unavailable");
  }
  page.location.href = sourceUrl;
  selectedText = "𠮷".repeat(2001);
  const longCitation = await listener(cite, {url: sidebar});
  assert.equal(Array.from(longCitation.record.quote.text).length, 2000);
  assert.equal(longCitation.record.quote.truncated, true);
  selectedText = "";
  assert.equal((await listener(cite, {url: sidebar})).error, "selection_empty");

  const first = await send(ask);
  assert.equal(first.answer, "总结");
  const context = JSON.parse(requests[0].prompt.split("\n")[1]);
  assert.equal(Object.hasOwn(context.page, "url"), false);
  assert.doesNotMatch(requests[0].prompt, /example\.com/);
  assert.equal(context.page.description, "文章摘要");
  assert.equal(context.page.title, "文章标题");
  assert.equal(context.page.text, "文章正文");
  assert.deepEqual(context.page.fields, []);
  assert.equal(requests[0].image, undefined);

  nativeAnswer = {ok: true, answer: '{"answer":"建议如下","fill":{"index":0,"value":"海洋"}}'};
  const second = await send({...ask, includeFields: true, includeScreenshot: true,
    history: [{role: "assistant", text: first.answer}], documentId: first.documentId});
  assert.equal(second.suggestion.value, "海洋");
  assert.equal(second.suggestion.label, "查询主题");
  assert.equal(page.field.value, "");
  assert.deepEqual(screenshotWindows, [2]);
  assert.equal(canvas.width, 1024);
  assert.equal(requests[1].image, imageData);
  const followup = JSON.parse(requests[1].prompt.split("\n")[1]);
  assert.deepEqual(followup.page.fields, [{index: 0, label: "查询主题"}]);
  assert.deepEqual(followup.history, [{role: "assistant", text: "总结"}]);

  const confirmation = {type: "fill", windowId: 2, tabId: second.tabId, id: second.id, ...second.suggestion};
  tabId++;
  assert.match((await send(confirmation)).error, /切换/);
  tabId--;
  assert.equal((await send(confirmation)).ok, true);
  assert.equal(page.field.value, "海洋");
  assert.deepEqual(page.field.events, ["input", "change"]);
  assert.equal(page.filled.value, "Alice");
  assert.equal((await send(confirmation)).ok, undefined);

  replaceDuringCapture = true;
  assert.equal((await send({...ask, includeScreenshot: true})).error, "page_changed");
  assert.equal(requests.length, 2);
  assert.match((await send(confirmation)).error, /变化/);
  assert.equal(page.field.value, "");
  nativeAnswer = new Error("native host exited");
  assert.equal((await send(ask)).error, "service_unavailable");
  nativeAnswer = {ok: false, error: "offline"};
  assert.equal((await send(ask)).error, "offline");
  nativeAnswer = {ok: false, error: "private traceback"};
  assert.equal((await send(ask)).error, "server");

  const port = {name: "ming-ai-chat", sender: {url: sidebar}, onMessage: eventSlot(),
    onDisconnect: eventSlot(), postMessage: () => assert.fail("Cancelled requests must not publish")};
  const count = requests.length;
  connect(port);
  const cancelled = port.onMessage.emit(ask);
  port.onDisconnect.emit();
  await cancelled;
  assert.equal(requests.length, count);

  const fallback = askPort();
  onNativeRequest = native => {
    native.onMessage.emit({type: "fallback"});
    native.onMessage.emit({type: "done", answer: "完整回答"});
    assert.equal(native.disconnected, true);
  };
  await fallback.port.onMessage.emit(ask);
  assert.deepEqual(fallback.posted.map(event => event.phase ?? event.type), ["thinking", "fallback", "result"]);
  assert.equal(fallback.posted.at(-1).result.answer, "完整回答");

  const streaming = askPort();
  let startNative;
  const nativeStarted = new Promise(resolve => { startNative = resolve; });
  onNativeRequest = startNative;
  const processing = streaming.port.onMessage.emit(ask);
  const native = await nativeStarted;
  native.onMessage.emit({type: "delta", seq: 1, text: "第一段"});
  streaming.port.onDisconnect.emit();
  assert.equal(native.disconnected, true);
  native.onMessage.emit({type: "delta", seq: 2, text: "迟到"});
  await processing;
  assert.deepEqual(streaming.posted.map(event => event.text ?? event.phase), ["thinking", "第一段"]);
}

async function setupSidebar() {
  const handlers = new Map();
  const elements = {};
  function makeElement(id) {
    return {
      value: "", textContent: "", hidden: false, dataset: {}, children: [],
      get firstElementChild() { return this.children[0]; },
      setAttribute(name, value) {
        if (name === "id") {
          id = value;
          elements[id] = this;
        }
      },
      before(item) { this.previousElementSibling = item; },
      addEventListener(type, listener) { handlers.set(`${id}:${type}`, listener); },
      append(...items) {
        for (const item of items) {
          item.parent = this;
          this.children.push(item);
        }
      },
      replaceChildren(...items) { this.children = []; this.append(...items); },
      remove() { this.parent.children = this.parent.children.filter(item => item !== this); },
      focus() { this.focused = true; },
    };
  }
  const ids = ["conversation", "examples", "status", "question", "screenshot", "fields", "send", "chat",
    "suggestion", "proposal", "dismiss", "apply", "cancel", "close", "read-selection", "clear-selection",
    "selection-preview", "selection-text", "selection-truncated"];
  for (const id of ids) elements[id] = makeElement(id);
  const sidebarRequests = [];
  let activate;
  const frames = [];
  let closes = 0;
  const sidebarBrowser = {
    windows: {getCurrent: async () => ({id: 2})},
    tabs: {
      query: async () => [{id: 17}],
      onActivated: {addListener(callback) { activate = callback; }},
      onUpdated: {addListener() {}},
    },
    runtime: {
      connect({name}) {
        assert.ok(["ming-ai-chat", "ming-ai-rewrite"].includes(name));
        const port = {onMessage: eventSlot(), onDisconnect: eventSlot(), disconnected: false,
          disconnect() { this.disconnected = true; },
          postMessage(message) {
            sidebarRequests.push({message, port, name,
              phase: (phase = "thinking") => port.onMessage.emit({type: "phase", phase}),
              delta: text => port.onMessage.emit({type: "delta", text}),
              resolve: result => port.onMessage.emit({type: "result", result})});
          }};
        return port;
      },
      sendMessage(message) {
        return new Promise(resolve => sidebarRequests.push({message, resolve}));
      },
    },
    sidebarAction: {async close() { closes++; }},
  };
  const sidebarDocument = {getElementById: id => elements[id], createElement: makeElement,
    createTextNode: data => ({data, appendData(text) { this.data += text; }}),
    addEventListener: (type, handler) => handlers.set(`document:${type}`, handler)};
  const context = vm.createContext({browser: sidebarBrowser, document: sidebarDocument,
    requestAnimationFrame: callback => frames.push(callback)});
  vm.runInContext(readFileSync(join(extension, "sidebar/sidebar.js"), "utf8"), context);
  const tick = () => new Promise(resolve => setImmediate(resolve));
  await tick();
  return {handlers, elements, sidebarRequests, activate, frames, closes: () => closes,
    statuses: vm.runInContext("PHASE_TEXT", context), errors: vm.runInContext("ERROR_TEXT", context),
    submit: () => handlers.get("chat:submit")({preventDefault() {}})};
}

async function runSidebar() {
  const {handlers, elements, sidebarRequests, activate, submit, frames} = await setupSidebar();
  const example = {dataset: {question: "请总结。"}};
  handlers.get("examples:click")({target: {closest: () => example}});
  assert.equal(elements.question.value, "请总结。");
  assert.equal(elements.question.focused, true);
  assert.equal(sidebarRequests.length, 0);
  elements.screenshot.checked = true;
  elements.fields.checked = true;
  await submit();
  assert.equal(elements.send.disabled, true);
  assert.equal(elements.screenshot.checked, false);
  assert.equal(sidebarRequests[0].message.includeScreenshot, true);
  activate({windowId: 2, tabId: 18});
  elements.question.value = "新页面重点是什么？";
  await submit();
  sidebarRequests[0].resolve({answer: "旧页面答案", documentId: "old"});
  assert.equal(elements.send.disabled, true);
  assert.equal(elements.conversation.children.length, 0);
  assert.equal(sidebarRequests[1].message.tabId, 18);
  assert.equal(sidebarRequests[1].message.includeScreenshot, false);
  sidebarRequests[1].resolve({answer: "说明", documentId: "new", id: "token", tabId: 18,
    suggestion: {index: 0, label: "主题", value: "海洋"}});
  frames.shift()();
  frames.shift()();
  assert.equal(elements.send.disabled, false);
  assert.equal(elements.suggestion.hidden, false);
  assert.match(elements.proposal.textContent, /海洋/);
  const confirm = handlers.get("apply:click")();
  assert.equal(sidebarRequests[2].message.type, "fill");
  sidebarRequests[2].resolve({ok: true});
  await confirm;
  assert.match(elements.status.textContent, /已填写/);
}

async function testStagesAndCancel() {
  const {handlers, elements, sidebarRequests, frames, closes, statuses, submit} = await setupSidebar();
  const assertPhase = phase => {
    assert.equal(elements.status.dataset.state, phase);
    assert.equal(elements.status.textContent, statuses[phase]);
  };
  elements.question.value = "请总结";
  await submit();
  assertPhase("reading");
  sidebarRequests[0].phase();
  assertPhase("thinking");
  sidebarRequests[0].resolve({answer: "总结", documentId: "doc"});
  assertPhase("arranging");
  frames.shift()();
  assertPhase("arranging");
  frames.shift()();
  assert.equal(elements.status.dataset.state, "success");
  assert.equal(elements.conversation.children.length, 2);
  elements.question.value = "取消这条";
  await submit();
  sidebarRequests[1].phase();
  handlers.get("cancel:click")();
  assert.equal(elements.status.dataset.state, "idle");
  assert.equal(elements.send.disabled, false);
  assert.equal(elements.cancel.hidden, true);
  assert.equal(elements.question.value, "取消这条");
  assert.equal(sidebarRequests[1].port.disconnected, true);
  sidebarRequests[1].resolve({answer: "迟到的回复", documentId: "doc"});
  assert.equal(elements.conversation.children.length, 2);
  await submit();
  handlers.get("document:keydown")({key: "Escape", isComposing: true});
  assert.equal(closes(), 0);
  handlers.get("document:keydown")({key: "Escape"});
  assert.equal(closes(), 1);
  assert.equal(elements.status.dataset.state, "idle");
}

async function testErrorCopy() {
  const {elements, sidebarRequests, errors, submit} = await setupSidebar();
  const copy = {offline: "网络好像断了，检查一下再试", timeout: "等太久了，重试一下",
    auth: "请先在设置中登录 Ming 账户。", quota: "当前额度或请求频率已达到上限。",
    chat_unavailable: "站点暂未提供桌面聊天。没有切换至其他收费接口。",
    billing_blocked: "当前没有可用套餐或免费资格。未使用按量余额。",
    denied: "请在 Ming 账户检查若蘅的云服务权限。",
    conflict: "资格已变化或此请求已处理。请核对用量，系统没有重发。",
    text_only: "桌面聊天仅支持纯文字，请取消附加截图。",
    server: "AI 服务暂时出问题，稍后再试", bad_request: "这次请求发错了，换个说法试试"};
  const cases = ["service_unavailable", "page_unreadable", ...Object.keys(copy), "raw-traceback"];
  for (const [index, code] of cases.entries()) {
    elements.question.value = "再次发送";
    await submit();
    sidebarRequests[index].resolve({error: code});
    assert.equal(elements.status.dataset.state, "error");
    assert.equal(elements.status.textContent, errors[code] ?? errors.request_failed);
    if (code in copy) assert.equal(errors[code], copy[code]);
    assert.notEqual(elements.status.textContent, code);
    assert.equal(elements.question.value, "再次发送");
  }
  assert.equal(new Set(cases.slice(0, 3).map(code => errors[code])).size, 3);
}

async function testSequence(scenario) {
  let scheduled;
  const {ask, askPort} = await setupBackground({setTimeout(callback, delay) {
    if (delay === 12000) return callback;
    assert.equal(delay, 5000);
    scheduled = callback;
    return callback;
  }, clearTimeout(callback) { if (callback === scheduled) scheduled = undefined; }});
  let native;
  let markStarted;
  const started = new Promise(resolve => { markStarted = resolve; });
  onNativeRequest = port => { native = port; markStarted(); };
  const {port, posted} = askPort();
  const processing = port.onMessage.emit(ask);
  await started;
  const delta = (seq, text) => native.onMessage.emit({type: "delta", seq, text});
  const done = (delta_count, char_count) => native.onMessage.emit({type: "done", delta_count, char_count});
  const shown = () => posted.filter(event => event.type === "delta").map(event => event.text).join("");
  delta(1, "甲");
  if (scenario === "duplicate") {
    delta(1, "重复");
    delta(2, "乙");
    done(2, 2);
  } else if (scenario === "reorder") {
    delta(3, "🀄");
    const originalTimer = scheduled;
    delta(3, "重复");
    assert.equal(scheduled, originalTimer);
    done(3, 3);
    native.onDisconnect.emit();
    assert.equal(shown(), "甲");
    delta(2, "乙");
  } else if (scenario === "window") {
    for (let seq = 3; seq <= 11; seq++) delta(seq, "未补齐");
  } else if (scenario === "large_gap") {
    delta(6, "跨过四个缺号");
  } else if (scenario === "stats") {
    done(1, 7);
  } else {
    done(2, 2);
    native.onDisconnect.emit();
    assert.equal(native.disconnected, false);
    assert.equal(shown(), "甲");
    scheduled();
  }
  assert.equal(native.disconnected, true);
  await processing;
  assert.equal(scheduled, undefined);
  const result = posted.at(-1).result;
  const complete = ["duplicate", "reorder"].includes(scenario);
  assert.equal(result.answer, complete ? (scenario === "reorder" ? "甲乙🀄" : "甲乙") : "甲");
  assert.equal(shown(), result.answer);
  assert.equal(Boolean(result.partial), !complete);
  if (!complete) {
    const {elements, sidebarRequests, frames, submit} = await setupSidebar();
    elements.question.value = "测试缺号";
    await submit();
    sidebarRequests[0].delta("甲");
    sidebarRequests[0].resolve(result);
    frames.shift()();
    frames.shift()();
    assert.equal(elements.status.dataset.state, "partial");
    assert.match(elements.conversation.children[1].children[0].textContent, /部分结果/);
    assert.equal(elements.conversation.children[1].children[1].data, "甲");
  }
}

async function testSelection() {
  const {ask, send} = await setupBackground();
  const previewRequest = {type: "read-selection", windowId: ask.windowId, tabId: ask.tabId};
  selectedText = "甲".repeat(1999) + "🀄不发送";
  assert.equal(listener(previewRequest, {url: "https://example.org/"}), undefined);
  const selected = await listener(previewRequest, {url: sidebar});
  assert.equal(requests.length, 0);
  assert.equal(selected.truncated, true);
  assert.equal(Array.from(selected.text).length, 2000);
  assert.equal(selected.text.endsWith("🀄"), true);
  assert.deepEqual(Object.keys(selected).sort(), ["id", "text", "truncated"]);
  const {handlers, elements, sidebarRequests, frames, submit} = await setupSidebar();
  const reading = handlers.get("read-selection:click")();
  await Promise.resolve();
  assert.equal(sidebarRequests[0].message.type, "read-selection");
  sidebarRequests[0].resolve(selected);
  await reading;
  assert.equal(elements["selection-text"].textContent, selected.text);
  assert.equal(elements["selection-truncated"].hidden, false);
  assert.equal(elements.question.focused, true);
  assert.equal(elements.screenshot.disabled, true);
  elements.question.value = "这是什么意思？";
  await submit();
  const message = sidebarRequests[1].message;
  assert.equal(message.selection.text, selected.text);
  const answer = await send({...message, includeScreenshot: true, includeFields: true, history: [{text: "私密"}]});
  const payload = JSON.parse(requests[0].prompt.split("\n")[1]);
  assert.deepEqual(payload, {question: "这是什么意思？", selection: selected.text});
  assert.equal(requests[0].image, undefined);
  sidebarRequests[1].resolve(answer);
  frames.shift()();
  frames.shift()();
  assert.equal(elements["selection-preview"].hidden, true);
  page = newPage();
  assert.equal((await send(message)).error, "page_changed");
  assert.equal(requests.length, 1);
}

async function testStreamingSidebar() {
  const {handlers, elements, sidebarRequests, frames, submit} = await setupSidebar();
  elements.question.value = "总结一下";
  await submit();
  const request = sidebarRequests[0];
  request.phase();
  request.delta("第一段");
  assert.equal(elements.status.dataset.state, "streaming");
  const bubble = elements.conversation.children[1];
  const body = bubble.children[1];
  assert.equal(body.data, "第一段");
  request.delta("、第二段");
  assert.equal(body.data, "第一段、第二段");
  assert.equal(elements.conversation.children[1].children[1], body);
  request.resolve({answer: body.data, documentId: "doc"});
  frames.shift()();
  frames.shift()();
  assert.equal(elements.status.dataset.state, "success");
  assert.equal(elements.conversation.children.length, 2);
  assert.equal(elements.conversation.children[1], bubble);

  elements.question.value = "再总结";
  await submit();
  sidebarRequests[1].delta("未完成");
  handlers.get("cancel:click")();
  sidebarRequests[1].delta("迟到");
  assert.equal(elements.status.dataset.state, "idle");
  assert.equal(elements.conversation.children.length, 2);
}

async function testFallbackSidebar() {
  const {elements, sidebarRequests, frames, statuses, submit} = await setupSidebar();
  elements.question.value = "兼容旧服务";
  await submit();
  const request = sidebarRequests[0];
  request.phase();
  request.phase("fallback");
  assert.equal(elements.status.dataset.state, "fallback");
  assert.equal(elements.status.textContent, statuses.fallback);
  assert.equal(elements.conversation.children.length, 0);
  request.resolve({answer: "完整回答", documentId: "doc"});
  frames.shift()();
  frames.shift()();
  assert.equal(elements.status.dataset.state, "success");
  assert.equal(elements.conversation.children[1].children[1].data, "完整回答");
}

async function testRewriteBackground() {
  const {askPort} = await setupBackground();
  const args = {windowId: 2, tabId};
  const read = extra => listener({type: "read-rewrite", ...args, ...extra}, {url: sidebar});
  const apply = (id, replacement) => listener({type: "apply-rewrite", id, replacement, ...args}, {url: sidebar});
  const send = async (id, extra) => {
    const {port, posted} = askPort("ming-ai-rewrite");
    await port.onMessage.emit({type: "rewrite", id, goal: "更简洁", ...args, ...extra});
    return posted;
  };
  const original = "private-prefix [想要改写] private-suffix";
  page.field.value = original;
  page.field.selectionStart = original.indexOf("[");
  page.field.selectionEnd = original.indexOf("]") + 1;
  const first = await read();
  assert.equal(first.text, "[想要改写]");
  assert.equal(requests.length, 0, "capture must not send anything");
  assert.equal((await apply(first.id, "未经预览")).error, "rewrite_stale");
  assert.equal(page.field.value, original);
  const capture = await read();
  const untrusted = askPort("ming-ai-rewrite", "https://example.org/");
  assert.equal(untrusted.port.onMessage.emit({type:"rewrite", id:capture.id, goal:"更简洁", ...args}), undefined);

  nativeAnswer = {ok: true, answer: '{"replacement":"更清楚"}'};
  const events = await send(capture.id, {text: "forged extra payload", includeScreenshot: true});
  assert.equal(events.at(-1).result.replacement, "更清楚");
  assert.deepEqual(events.map(event => event.type), ["phase", "result"]);
  assert.equal(requests.length, 1);
  assert.equal(requests[0].image, undefined);
  const input = JSON.parse(requests[0].prompt.split("\n")[1]);
  assert.deepEqual(input, {instruction:"更简洁", selection:"[想要改写]"});
  assert.doesNotMatch(requests[0].prompt, /outside|private-|example|文章标题|forged/);
  assert.equal(page.field.value, original);
  assert.equal((await apply(capture.id, "更清楚")).ok, true);
  assert.equal(page.field.value, "private-prefix 更清楚 private-suffix");
  assert.equal(page.field.events.length, 0, "must not synthesize input/change/submit");
  assert.equal((await apply(capture.id, "更清楚")).error, "rewrite_stale");

  for (const [mutate, revert] of [
    [() => {page.field.value = "outside changed";}, () => {page.field.value = original;}],
    [() => {page.field.selectionEnd--;}, () => {page.field.selectionEnd++;}],
    [() => {page.location.href += "/different";}, () => {page.location.href = page.location.href.slice(0,-10);}],
    [() => {page.field.name = "otp";}, () => {page.field.name = "查询主题";}],
    [() => {page.document.activeElement = page.filled;}, () => {page.document.activeElement = page.field;}],
  ]) {
    page.field.value = original;
    const snapshot = await read();
    assert.equal((await send(snapshot.id)).at(-1).result.replacement, "更清楚");
    mutate();
    assert.equal((await apply(snapshot.id, "更清楚")).error, "rewrite_stale");
    revert();
  }

  const changedProposal = await read();
  assert.equal((await send(changedProposal.id)).at(-1).result.replacement, "更清楚");
  assert.equal((await apply(changedProposal.id, "改成未审核内容")).error, "rewrite_stale");
  assert.equal(page.field.value, original);

  page.document.activeElement = page.password;
  assert.equal((await read()).error, "rewrite_field");
  page.document.activeElement = page.field;
  page.field.form = {elements:[page.field,page.password]};
  assert.equal((await read()).error, "rewrite_field");
  page.field.form = undefined;
  page.field.autocomplete = "one-time-code";
  assert.equal((await read()).error, "rewrite_field");
  page.field.autocomplete = "";
  assert.equal((await read({tabId:99})).error, "rewrite_stale");

  for (const answer of ['{"replacement":"一行\\n另一行"}', '{"replacement":"正文","other":"ignore"}',
    '{"replacement":"不可\\u202e读"}', '普通文本，不是 JSON', '{"replacement":""}']) {
    nativeAnswer = {ok: true, answer};
    const active = await read();
    assert.equal((await send(active.id)).at(-1).result.error, "rewrite_format");
    assert.equal(page.field.value, original);
  }

  for (const replacement of ["[想要改写]", "选中文字：想要改写。", "想要 改写！"]) {
    nativeAnswer = {ok: true, answer: JSON.stringify({replacement})};
    const active = await read();
    assert.equal((await send(active.id)).at(-1).result.error, "rewrite_unchanged");
    assert.equal((await apply(active.id, replacement)).error, "rewrite_stale");
    assert.equal(page.field.value, original);
  }

  page.field.value = "超".repeat(1201);
  page.field.selectionStart = 0;
  page.field.selectionEnd = 1201;
  assert.equal((await read()).error, "rewrite_limit");

  page.document.activeElement = page.description;
  page.description.value = "前段 [原文] 后段";
  page.description.selectionStart = 3;
  page.description.selectionEnd = 7;
  const multiline = await read();
  nativeAnswer = {ok:true, answer: JSON.stringify({replacement:"改写一\n改写二"})};
  assert.equal((await send(multiline.id)).at(-1).result.replacement, "改写一\n改写二");
  page.description.maxLength = 9;
  assert.equal((await apply(multiline.id, "改写一\n改写二")).error, "rewrite_format");
  assert.equal(page.description.value, "前段 [原文] 后段");
  page.description.maxLength = 100;
  const allowed = await read();
  assert.equal((await send(allowed.id)).at(-1).result.replacement, "改写一\n改写二");
  assert.equal((await apply(allowed.id, "改写一\n改写二")).ok, true);
  assert.equal(page.description.value, "前段 改写一\n改写二 后段");
  assert.equal(page.description.events.length, 0);
}

async function testRewriteSidebar() {
  const {handlers, elements, sidebarRequests, activate} = await setupSidebar();
  const local = handlers.get("rewrite-capture:click")();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(sidebarRequests.length, 1);
  assert.equal(sidebarRequests[0].message.type, "read-rewrite");
  sidebarRequests[0].resolve({id:"1-2-3-4", text:"输入框里的原文", label:"简介"});
  await local;
  assert.equal(elements["rewrite-source"].textContent, "输入框里的原文");
  assert.equal(elements["rewrite-details"].hidden, false);
  assert.match(elements["rewrite-status"].textContent, /尚未发送/);
  assert.equal(sidebarRequests.length, 1);
  handlers.get("rewrite-generate:click")();
  const request = sidebarRequests[1];
  assert.equal(request.name, "ming-ai-rewrite");
  assert.equal(request.message.type, "rewrite");
  assert.equal(Object.hasOwn(request.message,"text"), false);
  request.resolve({replacement:"改写后"});
  assert.equal(sidebarRequests.length, 2, "preview must not apply");
  assert.equal(elements["rewrite-revised"].textContent, "改写后");
  assert.equal(elements["rewrite-result"].hidden, false);

  const confirm = handlers.get("rewrite-confirm:click")();
  assert.equal(sidebarRequests[2].message.type, "apply-rewrite");
  assert.equal(sidebarRequests[2].message.replacement, "改写后");
  sidebarRequests[2].resolve({ok:true});
  await confirm;
  assert.equal(elements["rewrite-details"].hidden, true);
  assert.match(elements["rewrite-status"].textContent, /已替换/);
  sidebarRequests[3].resolve({ok:true});

  const second = handlers.get("rewrite-capture:click")();
  await new Promise(resolve => setImmediate(resolve));
  sidebarRequests[4].resolve({id:"5-2-3-4", text:"另一段", label:"简介"});
  await second;
  handlers.get("rewrite-generate:click")();
  const pending = sidebarRequests[5];
  activate({windowId:2, tabId:99});
  assert.equal(pending.port.disconnected, true);
  pending.resolve({replacement:"迟到的改写"});
  assert.equal(elements["rewrite-result"].hidden,true);
  assert.equal(sidebarRequests.some(({message}) => message.type === "apply-rewrite" && message.id === "5-2-3-4"),false);
  sidebarRequests[6].resolve({ok:true});
}

const suites = {rewrite: () => testRewriteBackground().then(testRewriteSidebar), extension: () => run().then(runSidebar), stages: testStagesAndCancel, errors: testErrorCopy,
  streaming: testStreamingSidebar, fallback: testFallbackSidebar, selection: testSelection,
  duplicate: () => testSequence("duplicate"), reorder: () => testSequence("reorder"),
  gap: () => testSequence("gap"), large_gap: () => testSequence("large_gap"),
  window: () => testSequence("window"), stats: () => testSequence("stats")};
suites[process.argv[3] || "extension"]().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
