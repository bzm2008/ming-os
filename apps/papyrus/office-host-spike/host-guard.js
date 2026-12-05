/* The desktop SDK bootstraps via its host frame; reject sibling and stray messages. */
window.addEventListener('message',event=>{
  if (window.parent === window || event.source !== window.parent) event.stopImmediatePropagation();
},true);
