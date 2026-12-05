import {createOfficeFlow} from './commands.mjs';
const $=id=>document.getElementById(id);
const asc=window.Asc;
const modes={
 word:['wordRewrite','先选中完整的一段文字，再改写这段。','把选中的这段活动介绍浓缩成一个 6 到 12 字的中文标题，只要标题。'],
 slide:['slideBox','在当前幻灯片插入可编辑的文本框。','请为这页春日手作市集做一条不超过 16 字的中文宣传语。'],
 pdf:['pdfNote','在当前页添加便签，不替换 PDF 原文。','活动通知还缺日期和报名方式。给主办方一句审阅意见，提醒补齐后再发布，不要编造。']
};
let flow,kind,mode,cfg,busy=false;
const say=value=>{$('status').textContent=value};
function lock(yes){
 busy=yes;$('send').disabled=yes||!cfg||!mode;$('example').disabled=yes||!mode;
 $('prompt').disabled=yes;$('share').disabled=yes;
}
function clear(){
 flow?.clear(); $('apply').disabled=true; $('result').value='';
}
async function configuration(){
 let raw;
 try{
   raw=await new Promise((done,fail)=>{
     const req=new XMLHttpRequest();
     req.open('GET','./bridge-config.json');
     req.timeout=1800;
     req.onload=()=>{try{done(JSON.parse(req.responseText));}catch(e){fail(e);}};
     req.onerror=fail;req.ontimeout=fail;req.send();
   });
 }catch{}
 if(raw && /^http:\/\/127\.0\.0\.1:[0-9]{1,5}\/plan$/.test(raw.url) && /^[A-Za-z0-9_-]{30,90}$/.test(raw.token))
   cfg=raw;
 $('provider').textContent=cfg?(cfg.mode==='local'?'本地模型 · Qwen 真实推理':'Scallion · 系统账户'): '模型未连接';
}
if(asc?.plugin)asc.plugin.init=async()=>{
 kind=asc.plugin.info.editorType;
 if(kind==='word'){
   const isPdf=await new Promise(done=>{
     const timer=setTimeout(()=>done(false),2500);
     try{asc.plugin.callCommand(function(){return typeof Api.CreateTextAnnot==='function';},false,false,result=>{clearTimeout(timer);done(result===true);});}
     catch(_){clearTimeout(timer);done(false);}
   });
   if(isPdf)kind='pdf';
 }
 mode=modes[kind]; flow=createOfficeFlow(asc.plugin,asc,kind);
 $('share-wrap').hidden=kind!=='word';
 if(mode)$('target-help').textContent=mode[1];
 else $('target-help').textContent='这一版对话编辑支持文字、演示、PDF。';
 await configuration();lock(false);
 say(cfg?'已连接模型。建议由你确认后才写入。':'还未连接模型；不会伪造回复。');
};
$('example').onclick=()=>{
 if(!mode)return;clear();$('prompt').value=mode[2];say('已填入示例，请点击生成建议。');
};
$('prompt').oninput=clear;
$('send').onclick=async()=>{
 if(!mode||!cfg||busy)return; clear();lock(true);
 try{
  const prompt=$('prompt').value.trim();
  if(!prompt)throw Error('请先描述要做的改动。');
  if(kind==='word'&&!$('share').checked)throw Error('请勾选发送选中文字，才能生成改写。');
  const [action]=mode;
  const original=await flow.target(action);
  say('正在生成建议… 文档还没有改动。');
  const r=await fetch(cfg.url,{method:'POST',headers:{'Content-Type':'application/json','Authorization':'Bearer '+cfg.token},
    body:JSON.stringify({kind,prompt,selection:kind==='word' && $('share').checked?original.display:undefined})});
  const data=await r.json();
  if(!r.ok||data.action!==action)throw Error(data.error||'模型没有提出可用的修改。');
  if(kind==='word' && data.value.trim()===original.display.trim())throw Error('建议与选中文字相同，未写入。请尝试更具体的改写要求。');
  const p=await flow.preview(data.action,data.value,original.fingerprint);
  $('result').value=[p.name,'建议：'+p.value,p.display?'原文：'+p.display:''].filter(Boolean).join('\n');
  $('apply').disabled=false;say('建议已生成。核对后可以确认写入。');
 }catch(e){say(e.message||'生成建议失败，没有写入。');}
 finally{lock(false);}
};
$('apply').onclick=async()=>{
 $('apply').disabled=true;lock(true);
 try{await flow.apply();say('已写入当前文档。现在可以保存并重开核对。');}
 catch(e){say(e.message);}
 finally{lock(false);}
};
$('hide').onclick=()=>asc?.plugin?.executeCommand?.('close','');
