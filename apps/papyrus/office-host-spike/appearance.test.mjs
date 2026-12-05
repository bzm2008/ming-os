import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
const read=name=>readFileSync(new URL(name,import.meta.url),'utf8');
const m=JSON.parse(read('config.json'));
test('使用编辑器原生功能区入口，四类文档共用一个同窗右栏',()=>{
 assert.deepEqual(m.tab,{id:'papyrus-assistant',text:'文档助手',separator:true});
 assert.equal(m.variations.length,1);
 const [view]=m.variations;
 assert.equal(view.type,'panelRight');
 assert.equal(view.isActivated,true);
 assert.equal(view.url,'index.html');
 assert.deepEqual(view.EditorsSupport,['word','cell','slide','pdf']);
 assert.match(read('chat.mjs'),/executeCommand\?\.\('close'/);
});
test('界面预设保留白灰色、中性色标题和原有画布',()=>{
 const t=JSON.parse(read('ming-light.json'));
 assert.equal(t.type,'light');
 assert.equal(t.colors['background-normal'],'#FFFFFF');
 assert.equal(t.colors['toolbar-preferred-tab-style'],'line');
 assert.ok(Object.keys(t.colors).every(k=>!k.startsWith('canvas-')));
});
