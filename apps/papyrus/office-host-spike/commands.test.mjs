import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {createOfficeFlow,validate} from './commands.mjs';

function host(kind, api, getPage=()=>0) {
  const asc={};
  const plugin={
    info:{editorType:kind},
    executeMethod(name,args,callback) {assert.equal(name,'GetCurrentPage');callback(getPage());},
    callCommand(fn,close,recalc,callback) {
      assert.equal(close,false);
      const result=vm.runInNewContext('('+fn.toString()+')()', {Api:api,Asc:asc});
      callback(JSON.parse(JSON.stringify(result)));
    }
  };
  return createOfficeFlow(plugin,asc);
}

test('保留字体编辑与选区位置，预览不改文档',async()=>{
  let start=3, size=0;
  const range={GetText:()=> '相同文字',GetStartPos:()=>start,GetEndPos:()=>start+4,SetFontSize:x=>{size=x;}};
  const flow=host('word',{GetDocument:()=>({GetRangeBySelect:()=>range})});
  const preview=await flow.preview('wordSize','18.5');
  assert.equal(preview.value,18.5);assert.equal(size,0);
  start=8;
  await assert.rejects(flow.apply(),/目标已变化/);assert.equal(size,0);
  await flow.preview('wordSize','18.5');await flow.apply();assert.equal(size,37);
  await assert.rejects(flow.apply(),/请先生成预览/);
});

test('原生文字改写必须命中完整段落，并实际读回新正文',async()=>{
  let str='测试段落，尚未改写。', start=4;
  const p={GetText:()=>str,SetText:v=>{str=v;}};
  const range={GetText:()=>str,GetStartPos:()=>start,GetEndPos:()=>start+str.length,GetAllParagraphs:()=>[p]};
  const flow=host('word',{GetDocument:()=>({GetRangeBySelect:()=>range})});
  const old=await flow.target('wordRewrite');
  start++;
  await assert.rejects(flow.preview('wordRewrite','周末市集',old.fingerprint),/选区或页面已变化/);
  start--;
  await flow.preview('wordRewrite','周末市集',old.fingerprint);
  assert.equal(str,'测试段落，尚未改写。');
  await flow.apply();assert.equal(str,'周末市集');
});

test('表格确认数字写入，不覆盖公式或整片区域',async()=>{
  let formula='=1+2', address='$B$5', value=3;
  const range={GetAddress:()=>address,GetFormula:()=>formula,GetValue:()=>value,SetValue:v=>{value=v;}};
  const flow=host('cell',{GetActiveSheet:()=>({GetName:()=> '预算'}),GetSelection:()=>range});
  await assert.rejects(flow.preview('cellNumber','30'),/已有公式/);
  formula='';address='$B$5:$B$6';
  await assert.rejects(flow.preview('cellNumber','30'),/单元格/);
  address='$B$5';
  await flow.preview('cellNumber','30');assert.equal(value,3);
  await flow.apply();assert.equal(value,30);
});

test('演示在原生当前页增加形状，翻页后必须重做预览',async()=>{
  let index=0, content='', count=0;
  const slide={GetSlideIndex:()=>index,GetAllShapes:()=>[],AddObject:()=>{count++;}};
  const flow=host('slide',{
    GetPresentation:()=>({GetCurrentSlide:()=>slide,GetSlidesCount:()=>2}),
    CreateShape:()=>({SetPosition(){},GetDocContent:()=>({GetElement:()=>({AddElement(){}})})}),
    CreateNoFill(){},CreateStroke(){},CreateRun:()=>({AddText:t=>{content=t;},SetBold(){},SetFontSize(){},SetColor(){}}),HexColor(){}
  });
  await flow.preview('slideBox','周报');index=1;
  await assert.rejects(flow.apply(),/目标已变化/);assert.equal(count,0);
  await flow.preview('slideBox','周报');await flow.apply();
  assert.equal(count,1);assert.equal(content,'周报');
});

test('PDF 页码校验和原生便签写入',async()=>{
  let page=0, note='', saved=-1;
  const flow=host('pdf',{
    GetDocument:()=>({GetPage:i=>({AddObject:()=>{saved=i;}})}),
    CreateTextAnnot:()=>({SetContents:t=>{note=t;}})
  },()=>page);
  assert.equal((await flow.preview('pdfNote','核对金额')).name,'第 1 页');
  page=1;await assert.rejects(flow.apply(),/目标已变化/);
  await flow.preview('pdfNote','核对金额');await flow.apply();
  assert.equal(saved,1);assert.equal(note,'核对金额');
});

test('模型不能传入代码、公式、陌生操作或越权编辑类型',()=>{
  assert.throws(()=>validate('word','eval','1'));
  assert.throws(()=>validate('cell','cellNumber','=1+2'));
  assert.throws(()=>validate('slide','pdfNote','便签'));
  assert.throws(()=>validate('cell','cellSize','18.5'));
  assert.throws(()=>validate('word','wordSize','Infinity'));
});
