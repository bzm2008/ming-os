import assert from 'node:assert/strict';
import {test} from 'node:test';
import {createSelectionFlow, normalizeProof} from './selection.mjs';

function host(kind='word') {
  let selected='项目  进度  ';
  const calls=[];
  const plugin={ info:{editorType:kind}, executeMethod(name,args,callback) {
    calls.push([name,args]);
    callback(name==='GetSelectedText' ? selected : true);
  }};
  return {plugin,calls,set(value){selected=value}};
}

test('preview never writes; Word writes only after explicit apply',async()=>{
  const h=host();
  const f=createSelectionFlow(h.plugin);
  await f.capture();
  assert.deepEqual(f.proof(),{text:'项目 进度',changed:true});
  assert.equal(h.calls.filter(c=>c[0]==='PasteText').length,0);
  await f.apply();
  assert.deepEqual(h.calls.at(-1),['PasteText',['项目 进度']]);
  assert.equal(f.canWrite(),false);
});

test('stale selection does not touch the document',async()=>{
  const h=host(), f=createSelectionFlow(h.plugin);
  await f.capture(); f.proof(); h.set('其他内容');
  await assert.rejects(()=>f.apply(),/已变化/);
  assert.equal(h.calls.filter(c=>c[0]==='PasteText').length,0);
});

test('cells and slides cannot write in the prototype',async()=>{
  for (const kind of ['cell','slide','pdf']) {
    const h=host(kind),f=createSelectionFlow(h.plugin);
    await f.capture(); f.proof();
    assert.equal(f.canWrite(),false);
    await assert.rejects(()=>f.apply(),/没有可以写回/);
  }
});

test('oversized or empty selection rejected',async()=>{
  const h=host(),f=createSelectionFlow(h.plugin);
  for (const value of ['','  ','x'.repeat(12001)]) {
    h.set(value);
    await assert.rejects(()=>f.capture());
    assert.equal(f.canWrite(),false);
  }
  assert.equal(normalizeProof('a  b \r\nc  d '),'a b\nc d');
});
