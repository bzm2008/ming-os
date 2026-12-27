const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('mingChat', {
  localWorkflow: (action, payload) => ipcRenderer.invoke('ming-chat:workflow', action, payload),
  onLocalWorkflow: callback => {
    const listener = (_event, value) => callback(value);
    ipcRenderer.on('ming-chat:workflow-changed', listener);
    return () => ipcRenderer.removeListener('ming-chat:workflow-changed', listener);
  },
  listSessions: () => ipcRenderer.invoke('ming-chat:list'),
  createSession: () => ipcRenderer.invoke('ming-chat:create'),
  openSession: sessionId => ipcRenderer.invoke('ming-chat:open', sessionId),
  send: (sessionId, text, options = {}) => ipcRenderer.invoke('ming-chat:send', sessionId, text, options),
  selectFiles: (sessionId, count) => ipcRenderer.invoke('ming-chat:files-select', sessionId, count),
  fileAction: (sessionId, id, action) => ipcRenderer.invoke('ming-chat:file-action', sessionId, id, action),
  stop: sessionId => ipcRenderer.invoke('ming-chat:stop', sessionId),
  openApp: (sessionId, appId) => ipcRenderer.invoke('ming-chat:artifact', sessionId, appId),
  getDetail: (sessionId, runId, callId) => ipcRenderer.invoke('ming-chat:detail', sessionId, runId, callId),
  workspace: (action, payload = {}) => ipcRenderer.invoke('ming-chat:workspace', action, payload),
  linkConnector: (provider = 'github') => ipcRenderer.invoke('ming-chat:connector-link-start', provider),
  connectorLinkStatus: (provider = 'github') => ipcRenderer.invoke('ming-chat:connector-link-status', provider),
  openConnectorLogin: (provider = 'github') => ipcRenderer.invoke('ming-chat:connector-link-open', provider),
  openProvider: provider => ipcRenderer.invoke('ming-chat:connector-provider-open', provider),
  connector: (action, payload = {}) => ipcRenderer.invoke('ming-chat:connector', action, payload),
  onWorkspaceChanged: callback => {
    const listener = (_event, value) => callback(value);
    ipcRenderer.on('ming-chat:workspace-changed', listener);
    return () => ipcRenderer.removeListener('ming-chat:workspace-changed', listener);
  },
  getModel: sessionId => ipcRenderer.invoke('ming-chat:model-get', sessionId),
  setModel: (sessionId, modelId, policy) => ipcRenderer.invoke('ming-chat:model-set', sessionId, modelId, policy),
  getAccount: options => ipcRenderer.invoke('ming-chat:account', options),
  openAccountSettings: () => ipcRenderer.invoke('ming-chat:account-settings-open'),
  onAccountChanged: callback => {
    const listener = (_event, value) => callback(value);
    ipcRenderer.on('ming-chat:account-changed', listener);
    return () => ipcRenderer.removeListener('ming-chat:account-changed', listener);
  },
  startLogin: () => ipcRenderer.invoke('ming-chat:login-start'),
  openLogin: () => ipcRenderer.invoke('ming-chat:login-open'),
  pollLogin: () => ipcRenderer.invoke('ming-chat:login-poll'),
  logout: () => ipcRenderer.invoke('ming-chat:logout'),
  transcribe: (audioBase64, mimeType) => ipcRenderer.invoke('ming-chat:speech-transcribe', { audioBase64, mimeType }),
  checkUpdate: () => ipcRenderer.invoke('ming-chat:update-check'),
  downloadUpdate: version => ipcRenderer.invoke('ming-chat:update-download', version),
  reportProblem: payload => ipcRenderer.invoke('ming-chat:report-problem', payload),
  hosts: () => ipcRenderer.invoke('ming-chat:hosts'),
  selectHost: hostId => ipcRenderer.invoke('ming-chat:select-host', hostId),
  onRelayStatus: callback => {
    const listener = (_event, value) => callback(value);
    ipcRenderer.on('ming-chat:relay-status', listener);
    return () => ipcRenderer.removeListener('ming-chat:relay-status', listener);
  },
  openExternal: url =>ipcRenderer.invoke('ming-chat:open-external', url),
  onEvent: callback => {
    const listener = (_event, value) => callback(value);
    ipcRenderer.on('ming-chat:event', listener);
    return () => ipcRenderer.removeListener('ming-chat:event', listener);
  },
});
