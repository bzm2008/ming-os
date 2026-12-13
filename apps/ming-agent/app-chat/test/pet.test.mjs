import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';
import { mountPet, mountPetDock } from '../pet.mjs';

function fixture() {
  const document = Object.assign(new EventTarget(), {
    hidden: false,
    defaultView: { CustomEvent },
    createElement(tag) { return new Element(tag); },
  });
  class Element extends EventTarget {
    ownerDocument = document;
    children = [];
    dataset = {};
    attributes = new Map();

    constructor(tag) {
      super();
      this.tagName = tag;
    }

    setAttribute(name, value) { this.attributes.set(name, value); }
    getAttribute(name) { return this.attributes.get(name); }
    removeAttribute(name) { this.attributes.delete(name); }
    append(...children) {
      this.children.push(...children);
      for (const child of children) child.parent = this;
    }
    replaceChildren(...children) {
      for (const child of this.children) child.parent = undefined;
      this.children = [];
      this.append(...children);
    }
    remove() {
      this.parent.children = this.parent.children.filter(child => child !== this);
    }
  }
  const host = document.createElement('div');
  const control = name => {
    const find = node => node.className === 'ming-pet__' + name ? node : node.children.map(find).find(Boolean);
    return find(host);
  };
  return { document, host, control };
}

test('pet states load their animated assets and a static first frame when motion is disabled', async () => {
  const { host, control } = fixture();
  const pet = mountPet(host);
  const labels = new Set();
  for (const phase of ['idle', 'thinking', 'working', 'waiting', 'completed', 'failed']) {
    pet.update(phase);
    assert.equal(host.children[0].dataset.state, phase);
    assert.equal(control('status').getAttribute('role'), 'status');
    labels.add(control('status').textContent);
    const imageUrl = control('image').src;
    assert.equal(imageUrl, new URL('../assets/ming-tea-' + phase + '.gif', import.meta.url).href);
    const image = await readFile(new URL(imageUrl));
    assert.equal(image.toString('ascii', 0, 3), 'GIF');
  }
  assert.equal(labels.size, 6);
  pet.update('unknown');
  assert.equal(host.children[0].dataset.state, 'idle');
  pet.destroy();
  assert.equal(host.children.length, 0);
});

test('collapse keeps the current status and motion controls respect visibility', () => {
  const { host, control, document } = fixture();
  const pet = mountPet(host, { state: 'working' });
  const root = host.children[0];
  control('collapse').dispatchEvent(new Event('click'));
  assert.equal(control('art').hidden, true);
  assert.equal(control('collapse').getAttribute('aria-expanded'), 'false');
  pet.update('waiting');
  assert.equal(root.dataset.state, 'waiting');
  assert.equal(control('status').textContent, '等待确认');
  control('collapse').dispatchEvent(new Event('click'));
  assert.equal(control('art').hidden, false);
  control('static').dispatchEvent(new Event('click'));
  assert.equal(root.dataset.motion, 'off');
  assert.match(control('image').src, /ming-tea-waiting-still\.png$/u);
  assert.equal(control('static').getAttribute('aria-pressed'), 'true');
  control('static').dispatchEvent(new Event('click'));
  assert.equal(root.dataset.motion, 'on');
  assert.match(control('image').src, /ming-tea-waiting\.gif$/u);
  document.hidden = true;
  document.dispatchEvent(new Event('visibilitychange'));
  assert.equal(root.dataset.motion, 'off');
  pet.destroy();
  document.hidden = false;
  document.dispatchEvent(new Event('visibilitychange'));
  assert.equal(root.dataset.motion, 'off');
});

test('locate uses the current task and a supplied callback takes precedence', () => {
  const { host, control } = fixture();
  let received;
  host.addEventListener('pet-locate', event => { received = event; });
  const pet = mountPet(host, { state: { phase: 'working', taskId: 'first' } });
  pet.update({ phase: 'waiting', taskId: 'second' });
  control('locate').dispatchEvent(new Event('click'));
  assert.equal(received.bubbles, true);
  assert.equal(received.detail.taskId, 'second');
  pet.update('idle');
  assert.equal(control('locate').hidden, true);
  pet.destroy();

  received = undefined;
  let located;
  const second = mountPet(host, { state: { phase: 'working', taskId: 'third' }, onLocate: detail => { located = detail; } });
  control('locate').dispatchEvent(new Event('click'));
  assert.equal(located.taskId, 'third');
  const art = control('art');
  assert.equal(art.tagName, 'button');
  assert.equal(art.disabled, false);
  second.update({phase: 'completed', taskId: 'fourth', static: true});
  art.dispatchEvent(new Event('click'));
  assert.deepEqual(located, {taskId: 'fourth', state: 'completed'});
  assert.equal(control('penguin').hidden, true);
  assert.equal(host.children[0].dataset.motion, 'off');
  second.update('working');
  assert.equal(control('penguin').hidden, true);
  assert.equal(art.disabled, true);
  assert.equal(received, undefined);
  second.destroy();
});

test('tool activity selects an action without an emoji expression overlay', () => {
  const { host, control } = fixture();
  const pet = mountPet(host, { state: { phase: 'working', taskId: 'run-1', toolName: 'ming_generate_image' } });
  const root = host.children[0];
  assert.equal(root.dataset.task, 'image');
  assert.equal(root.dataset.mood, 'working');
  assert.match(control('image').src, /ming-tea-image\.gif$/u);
  assert.equal(control('prop').textContent, '🎨');
  assert.match(control('status').textContent, /正在画画/u);
  assert.equal(control('expression'), undefined);

  pet.update({ phase: 'waiting', taskId: 'run-1', taskKind: 'video' });
  assert.equal(root.dataset.task, 'video');
  assert.equal(control('prop').hidden, true);
  assert.equal(control('expression'), undefined);
  assert.equal(pet.update({ phase: 'failed', taskKind: 'notification' }), undefined);
  assert.equal(root.dataset.mood, 'failed');
  assert.equal(control('expression'), undefined);
  pet.update({phase: 'working', toolName: 'search_web'});
  assert.match(control('image').src, /ming-tea-research\.gif$/u);
  pet.update({phase: 'working', taskKind: 'video'});
  assert.match(control('image').src, /ming-tea-video\.gif$/u);
  pet.update('acknowledged');
  assert.match(control('image').src, /ming-tea-acknowledged\.gif$/u);
  pet.destroy();
});

test('pet shows a disconnected state instead of falling back to idle', () => {
  const { host, control } = fixture();
  const pet = mountPet(host);
  pet.update('offline');
  assert.equal(host.children[0].dataset.state, 'offline');
  assert.equal(control('status').textContent, '连接中断');
  assert.match(control('image').src, /ming-tea-offline\.gif$/u);
  pet.destroy();
});

test('pet dock reflects live task state and opens the activity inspector', () => {
  const { host, control } = fixture();
  let opened = 0;
  const dock = mountPetDock(host, {onOpenInspector: () => { opened++; }});
  const button = host.children[0];
  assert.equal(button.getAttribute('aria-expanded'), 'false');
  dock.update({phase: 'working', taskKind: 'image', title: '正在制作海报', statusText: '查看当前执行步骤'});
  assert.equal(button.dataset.phase, 'working');
  assert.equal(button.children[0].src, new URL('../assets/ming-tea-image.gif', import.meta.url).href);
  assert.equal(button.children[1].children[0].textContent, '正在制作海报');
  button.dispatchEvent(new Event('click'));
  assert.equal(opened, 1);
  dock.setExpanded(true);
  assert.equal(button.getAttribute('aria-expanded'), 'true');
  dock.update({phase: 'failed', title: '任务失败', statusText: '可以查看失败原因'});
  assert.equal(button.dataset.phase, 'failed');
  dock.destroy();
  assert.equal(host.children.length, 0);
});


test('user supplied animations follow document and library tasks in both pet views', async () => {
  for (const toolName of ['ming_create_pdf', 'ming_export_word', 'ming_create_presentation']) {
    const {host, control} = fixture();
    const pet = mountPet(host, {state: {phase: 'working', toolName}});
    assert.match(control('image').src, /ming-tea-document\.gif$/u);
    assert.equal(control('expression'), undefined);
    pet.destroy();
  }
  for (const kind of ['document', 'organize']) {
    const {host, control} = fixture();
    const pet = mountPet(host, {state: {phase: 'working', taskKind: kind}});
    assert.match(control('image').src, new RegExp('ming-tea-' + kind + '\\.gif$'));
    assert.equal((await readFile(new URL(control('image').src))).toString('ascii', 0, 3), 'GIF');
    pet.update({phase: 'working', taskKind: kind, static: true});
    assert.ok((await readFile(new URL(control('image').src))).length > 0);
    pet.destroy();
    const dock = mountPetDock(host, {state: {phase: 'working', taskKind: kind}});
    assert.match(host.children[0].children[0].src, new RegExp('ming-tea-' + kind + '\\.gif$'));
    dock.destroy();
  }
});
