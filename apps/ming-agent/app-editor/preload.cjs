const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('mingEditor', {
  read: () => ipcRenderer.invoke('editor:read'),
  save: (code, revision) => ipcRenderer.invoke('editor:save', code, revision),
  preview: (code) => ipcRenderer.invoke('editor:preview', code),
  resetPreview: (code) => ipcRenderer.invoke('editor:reset-preview', code),
  onPreviewStopped: (callback) => { ipcRenderer.on('editor:preview-stopped', () => callback()); },
});
