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
  getClientRects() { return [1]; }
  matches() { return false; }
  closest() { return null; }
  dispatchEvent(event) { this.events.push(event.type); }
}

function newPage() {
  const field = new Input("text", "查询主题");
  const password = new Input("password", "password");
  const filled = new Input("text", "姓名", "Alice");
  const location = {href: "https://example.com/article?secret=token#private"};
  const document = {
    title: "文章标题",
    body: {innerText: "文章正文"},
    querySelector: selector => selector.startsWith("meta") ? {content: "文章摘要"} : null,
    querySelectorAll: () => [field, password, filled]
  };
  return vm.createContext({field, password, filled, document, location, URL, crypto: webcrypto, Event,
    HTMLInputElement: Input, HTMLTextAreaElement: class extends Input {},
    getComputedStyle: () => ({visibility: "visible"})});
}

async function run() {
  page = newPage();
  const browser = {
    runtime: {
      getURL: () => sidebar,
      onMessage: {addListener: callback => { listener = callback; }},
      onConnect: {addListener: callback => { connect = callback; }},
      connectNative: host => {
        assert.equal(host, "os.ming.browser");
        if (nativeAnswer instanceof Error) throw nativeAnswer;
        return {onMessage: eventSlot(), onDisconnect: eventSlot(), disconnected: false,
          disconnect() { this.disconnected = true; }, postMessage(message) {
          assert.equal(message.type, "stream");
          requests.push(message);
          if (onNativeRequest) onNativeRequest(this);
          else if (!nativeAnswer.ok) this.onMessage.emit({type: "error", error: nativeAnswer.error});
          else {
            this.onMessage.emit({type: "delta", text: nativeAnswer.answer});
            this.onMessage.emit({type: "done"});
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
    {browser, navigator, Image: DecodedImage, document: {createElement: () => canvas}});
  const ask = {type: "ask", windowId: 2, tabId, question: "帮我总结文章"};
  function askPort() {
    const posted = [];
    const port = {name: "ming-ai-chat", sender: {url: sidebar}, onMessage: eventSlot(),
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
  const foreignPort = {name: "ming-ai-chat", sender: {url: "https://example.com/"}, onMessage: eventSlot()};
  connect(foreignPort);
  assert.equal(foreignPort.onMessage.emit(ask), undefined);

  navigator.onLine = false;
  assert.equal((await send(ask)).error, "network");
  navigator.onLine = true;
  authorized = false;
  assert.equal((await send(ask)).error, "page_unreadable");
  authorized = true;
  assert.equal(requests.length, 0);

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
  nativeAnswer = {ok: false, error: "network"};
  assert.equal((await send(ask)).error, "network");
  nativeAnswer = {ok: false, error: "private traceback"};
  assert.equal((await send(ask)).error, "request_failed");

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
  native.onMessage.emit({type: "delta", text: "第一段"});
  streaming.port.onDisconnect.emit();
  assert.equal(native.disconnected, true);
  native.onMessage.emit({type: "delta", text: "迟到"});
  await processing;
  assert.deepEqual(streaming.posted.map(event => event.text ?? event.phase), ["thinking", "第一段"]);
}

async function setupSidebar() {
  const handlers = new Map();
  function makeElement(id) {
    return {
      value: "", textContent: "", hidden: false, dataset: {}, children: [],
      get firstElementChild() { return this.children[0]; },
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
    "suggestion", "proposal", "dismiss", "apply", "cancel", "close"];
  const elements = Object.fromEntries(ids.map(id => [id, makeElement(id)]));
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
        assert.equal(name, "ming-ai-chat");
        const port = {onMessage: eventSlot(), onDisconnect: eventSlot(), disconnected: false,
          disconnect() { this.disconnected = true; },
          postMessage(message) {
            sidebarRequests.push({message, port,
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
  const cases = ["service_unavailable", "network", "page_unreadable", "raw-traceback"];
  for (const [index, code] of cases.entries()) {
    elements.question.value = "再次发送";
    await submit();
    sidebarRequests[index].resolve({error: code});
    assert.equal(elements.status.dataset.state, "error");
    assert.equal(elements.status.textContent, errors[code] ?? errors.request_failed);
    assert.notEqual(elements.status.textContent, code);
    assert.equal(elements.question.value, "再次发送");
  }
  assert.equal(new Set(cases.slice(0, 3).map(code => errors[code])).size, 3);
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

const suites = {extension: () => run().then(runSidebar), stages: testStagesAndCancel, errors: testErrorCopy,
  streaming: testStreamingSidebar, fallback: testFallbackSidebar};
suites[process.argv[3] || "extension"]().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
