const { contextBridge, ipcRenderer } = require('electron');

if (process.isMainFrame) {
  contextBridge.exposeInMainWorld('mingPreviewShell', {
    ready: () => ipcRenderer.send('preview:ready'),
    storage: (method, data) => ipcRenderer.invoke('preview:storage', method, data),
  });
}
