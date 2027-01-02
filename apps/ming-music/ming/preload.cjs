const { contextBridge, ipcRenderer } = require('electron')
contextBridge.exposeInMainWorld('music',{
  invoke:(action,data)=>{
    const committing=['confirmPlaylist','applyMigration'].includes(action) && data?.confirmed === true
    if ((committing || ['connect','refreshSource','playback','official','m3u','forgetFolder','favorite','suggest','forget','delete','clearRecent','undo'].includes(action)) && !navigator.userActivation.isActive) {
      return Promise.resolve({ok:false,message:'请在窗口内确认操作'})
    }
    return ipcRenderer.invoke('music:invoke',action,data)
  },
  listen:callback=>ipcRenderer.on('music:event',(_e,message)=>callback(message))
})
