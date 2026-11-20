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
let page;
let listener;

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
      sendNativeMessage: async (host, message) => {
        assert.equal(host, "os.ming.browser");
        requests.push(message);
        return nativeAnswer;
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
  const send = message => listener(message, {url: sidebar});
  assert.equal(listener(ask, {url: "https://example.com/"}), undefined);

  navigator.onLine = false;
  assert.match((await send(ask)).error, /离线/);
  navigator.onLine = true;
  authorized = false;
  assert.match((await send(ask)).error, /授权/);
  authorized = true;
  assert.equal(requests.length, 0);

  const first = await send(ask);
  assert.equal(first.answer, "总结");
  const context = JSON.parse(requests[0].prompt.split("\n")[1]);
  assert.equal(context.page.url, "https://example.com/article");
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
  assert.match((await send({...ask, includeScreenshot: true})).error, /切换/);
  assert.equal(requests.length, 2);
  assert.match((await send(confirmation)).error, /变化/);
  assert.equal(page.field.value, "");
}

async function runSidebar() {
  const handlers = new Map();
  function makeElement(id) {
    return {
      value: "", textContent: "", hidden: false, dataset: {}, children: [],
      addEventListener(type, listener) { handlers.set(`${id}:${type}`, listener); },
      append(...items) { this.children.push(...items); },
      replaceChildren() { this.children = []; },
      focus() { this.focused = true; },
    };
  }
  const ids = ["conversation", "examples", "status", "question", "screenshot", "fields", "send", "chat",
    "suggestion", "proposal", "dismiss", "apply"];
  const elements = Object.fromEntries(ids.map(id => [id, makeElement(id)]));
  const sidebarRequests = [];
  let activate;
  const sidebarBrowser = {
    windows: {getCurrent: async () => ({id: 2})},
    tabs: {
      query: async () => [{id: 17}],
      onActivated: {addListener(callback) { activate = callback; }},
      onUpdated: {addListener() {}},
    },
    runtime: {
      sendMessage(message) {
        return new Promise(resolve => sidebarRequests.push({message, resolve}));
      },
    },
  };
  const sidebarDocument = {getElementById: id => elements[id], createElement: makeElement, createTextNode: String};
  vm.runInNewContext(readFileSync(join(extension, "sidebar/sidebar.js"), "utf8"),
    {browser: sidebarBrowser, document: sidebarDocument});
  const tick = () => new Promise(resolve => setImmediate(resolve));
  await tick();

  const example = {dataset: {question: "请总结。"}};
  handlers.get("examples:click")({target: {closest: () => example}});
  assert.equal(elements.question.value, "请总结。");
  assert.equal(elements.question.focused, true);
  assert.equal(sidebarRequests.length, 0);
  elements.screenshot.checked = true;
  elements.fields.checked = true;
  const submit = () => handlers.get("chat:submit")({preventDefault() {}});
  const first = submit();
  await tick();
  assert.equal(elements.send.disabled, true);
  assert.equal(elements.screenshot.checked, false);
  assert.equal(sidebarRequests[0].message.includeScreenshot, true);
  activate({windowId: 2, tabId: 18});
  elements.question.value = "新页面重点是什么？";
  const second = submit();
  await tick();
  sidebarRequests[0].resolve({answer: "旧页面答案", documentId: "old"});
  await first;
  assert.equal(elements.send.disabled, true);
  assert.equal(elements.conversation.children.length, 0);
  assert.equal(sidebarRequests[1].message.tabId, 18);
  assert.equal(sidebarRequests[1].message.includeScreenshot, false);
  sidebarRequests[1].resolve({answer: "说明", documentId: "new", id: "token", tabId: 18,
    suggestion: {index: 0, label: "主题", value: "海洋"}});
  await second;
  assert.equal(elements.send.disabled, false);
  assert.equal(elements.suggestion.hidden, false);
  assert.match(elements.proposal.textContent, /海洋/);
  const confirm = handlers.get("apply:click")();
  assert.equal(sidebarRequests[2].message.type, "fill");
  sidebarRequests[2].resolve({ok: true});
  await confirm;
  assert.match(elements.status.textContent, /已填写/);
  elements.question.value = "再次发送";
  const offline = submit();
  await tick();
  sidebarRequests[3].resolve({error: "当前处于离线状态"});
  await offline;
  assert.equal(elements.status.dataset.state, "error");
  assert.equal(elements.question.value, "再次发送");
}

run().then(runSidebar).catch(error => {
  console.error(error);
  process.exitCode = 1;
});
