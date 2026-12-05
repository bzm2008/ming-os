const assert = require('node:assert/strict');
const test = require('node:test');
const {registerFirstLaunch} = require('../apps/ming-browser/extension/first-launch.js');

function setup({managed=true, window={type:'normal', id:17}, seen=false}={}) {
  let install;
  const callbacks = new Set();
  const tabs = [];
  const api = {
    runtime: {onInstalled:{addListener(f){ install=f; }}, getURL: file => 'moz-extension://fixture/'+file},
    storage: {
      managed:{ async get(){ return {showRuohengOnFirstInstall:managed}; } },
      local:{
        async get(key){return {[key]:seen};},
        async set(){seen=true;},
      },
    },
    windows:{
      async getLastFocused(){return window;},
      onCreated:{addListener(f){callbacks.add(f);},removeListener(f){callbacks.delete(f);}},
    },
    tabs:{ async create(request){tabs.push(request);} },
  };
  registerFirstLaunch(api);
  return {tabs,callbacks,install:(reason)=>install({reason}),window(value){window=value;}};
}
test('only a fresh system-managed installation focuses the local startup page once', async()=>{
  const ua=setup();
  await ua.install('update');
  assert.deepEqual(ua.tabs,[]);
  await ua.install('install');
  await ua.install('install');
  assert.deepEqual(ua.tabs,[{windowId:17,url:'moz-extension://fixture/start/index.html',active:true}]);
});
test('normal manual installs and private windows do not open the assistant page',async()=>{
  for(const options of [{managed:false},{window:{type:'normal',id:19,incognito:true}},{seen:true}]) {
    const ua=setup(options);await ua.install('install');assert.deepEqual(ua.tabs,[]);
  }
});
test('if necessary wait for a public browser window before opening the local page',async()=>{
  const ua=setup({window:null});
  await ua.install('install');
  const [retry]=ua.callbacks;
  assert.ok(retry);
  retry({type:'normal',incognito:true,id:41});
  assert.deepEqual(ua.tabs,[]);
  ua.window({type:'normal',id:42});
  retry({type:'normal',id:42});
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(ua.callbacks.size,0);
  assert.deepEqual(ua.tabs,[{windowId:42,url:'moz-extension://fixture/start/index.html',active:true}]);
});
