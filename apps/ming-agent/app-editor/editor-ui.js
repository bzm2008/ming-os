import * as monaco from 'monaco-editor/esm/vs/editor/editor.api.js';
import 'monaco-editor/esm/vs/basic-languages/html/html.contribution.js';
import 'monaco-editor/esm/vs/basic-languages/css/css.contribution.js';
import 'monaco-editor/esm/vs/basic-languages/javascript/javascript.contribution.js';

globalThis.MonacoEnvironment = {
  getWorker: () => new Worker(new URL('./editor.worker.js', import.meta.url), { type: 'module' }),
};

const save = document.querySelector('#save');
const reset = document.querySelector('#reset');
const status = document.querySelector('#status');
const previewStatus = document.querySelector('#preview-status');
const host = window.mingEditor;
const report = (error) => {
  let message = error.message || '操作失败';
  if (error.code === 'VALIDATION_ERROR') {
    message = `代码错误：${message}`;
  } else if (error.code === 'ECONNRESET' || error.code === 'ETIMEDOUT') {
    message = '网络中断，请重试';
  } else if (error.code === 'EACCES') {
    message = '权限被拒绝';
  }
  status.textContent = message;
};
const reportPreview = (live) => {
  previewStatus.dataset.state = live ? 'live' : 'stopped';
  previewStatus.textContent = live ? '运行中' : '已暂停';
};

async function start() {
  const app = await host.read();
  let revision = app.revision;
  let savedCode = app.code;
  let loadingPreview;
  let saving = false;
  const name = document.querySelector('#name');
  name.textContent = app.app_id.slice(0, -37);
  document.title = `${name.textContent} · Ming 小程序编辑器`;
  const editor = monaco.editor.create(document.querySelector('#editor'), {
    value: app.code, language: 'html', theme: 'vs-dark', automaticLayout: true,
    fontSize: 14, minimap: { enabled: false }, scrollBeyondLastLine: false, tabSize: 2,
  });

  function changed() {
    const dirty = editor.getValue() !== savedCode;
    save.disabled = saving || !dirty;
    status.textContent = dirty ? '有未保存的更改' : '已保存';
  }

  async function saveChanges() {
    if (save.disabled) return;
    saving = true;
    save.disabled = true;
    const value = editor.getValue();
    try {
      ({ revision } = await host.save(value, revision));
      savedCode = value;
      saving = false;
      changed();
    } catch (error) {
      saving = false;
      changed();
      report(error);
    }
  }

  editor.onDidChangeModelContent(() => {
    changed();
    clearTimeout(loadingPreview);
    loadingPreview = setTimeout(() => {
      host.preview(editor.getValue()).then(reportPreview, report);
    }, 350);
  });
  editor.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyS, saveChanges);
  save.addEventListener('click', saveChanges);
  reset.addEventListener('click', async () => {
    reset.disabled = true;
    clearTimeout(loadingPreview);
    try {
      reportPreview(await host.resetPreview(editor.getValue()));
    } catch (error) {
      report(error);
    } finally {
      reset.disabled = false;
    }
  });
  host.onPreviewStopped(() => reportPreview(false));
  reset.disabled = false;
  changed();
  reportPreview(await host.preview(app.code));
}

start().catch(report);
