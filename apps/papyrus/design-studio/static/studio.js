const $=id=>document.getElementById(id);
const ACT={
 poster:['图形设计','海报、封面和社媒图','poster'],
 brand:['品牌物料','配色与主视觉','brand'],
 slide:['演示设计','可编辑的演示封面','slide'],
 motion:['动态视频','创建动态封面','motion']
};
const OFFICE=[['docx','文字（Word）','新建文字文档'],['xlsx','表格（Excel）','新建电子表格'],['pptx','演示（PPT）','新建演示文稿'],['pdf','PDF','新建 PDF 文档']];
let state, current, suggestion, originDoc, view='home', timer;
function el(tag, c, text){const e=document.createElement(tag);if(c)e.className=c;if(text)e.textContent=text;return e;}
function icon(name){let s=document.createElementNS('http://www.w3.org/2000/svg','svg');let u=document.createElementNS(s.namespaceURI,'use');u.setAttribute('href','icons.svg#'+name);s.append(u);s.setAttribute('aria-hidden','true');return s;}
function toast(text){$('toast').textContent=text;$('toast').hidden=false;clearTimeout(timer);timer=setTimeout(()=>$('toast').hidden=true,4200);}
async function api(action,data={}){
  const r=await fetch(action,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
  const a=await r.json();if(!r.ok)throw Error(a.error);return a.result;
}
const guard=f=>(...v)=>Promise.resolve().then(()=>f(...v)).catch(e=>toast(e.message));
function change(page){
  view=page;
  $('crumb').textContent=({home:'首页',projects:'项目与文档',systems:'设计系统',assets:'素材库',editor:'编辑设计'})[page];
  for(const name of ['home','systems','assets','editor'])$(name).hidden=name!==page;
  $('dashboard').hidden=!(page==='home'||page==='projects');
  $('show-all').hidden=page==='projects';$('list-title').textContent=page==='projects'?'项目与文档':'最近项目';
  $('context-label').hidden=page!=='editor';$('attach-context').checked=false;
  for(const b of document.querySelectorAll('.nav'))b.classList.toggle('on',b.dataset.page===page);
  $('office-history').hidden=page!=='projects';
  if(state)paint();
}
function quick(label,sub,kind,action){
  const b=el('button','quick-btn'),im=el('span','tile-icon '+kind), words=el('span');
  im.append(icon(kind));words.append(el('b','',label),el('small','',sub));b.append(im,words);b.onclick=guard(action);return b;
}
function card(i,asset){
  const outer=el('div','card'),b=el('button'), img=el('img'), body=el('div','card-body');
  img.src='work/'+i.id+'.svg?v='+i.rev;img.alt='';
  body.append(el('b','',i.title),el('small','',ACT[i.kind][0]+' · '+(asset?'复用为项目':'第 '+i.rev+' 版')));
  b.append(img,body);outer.append(b);
  b.onclick=guard(async()=>{if(asset){const j=await api('reuse',{id:i.id});toast('已从素材创建独立副本。');await reload();edit(j);}else edit(i);});
  return outer;
}
function paint(){
  const n=view==='home'?3:100;
  $('projects').replaceChildren(...state.projects.slice(0,n).map(p=>card(p,false)));
  if(!state.projects.length)$('projects').append(el('p','empty','还没有项目，试试上面的「新建创作」。'));
  $('asset-cards').replaceChildren(...state.assets.map(a=>card(a,true)));
  if(!state.assets.length)$('asset-cards').append(el('p','empty','还没有素材。打开一个设计，点击「保存到素材库」。'));
  $('od-list').hidden=!state.catalog;
  $('office-history-cards').replaceChildren(...(state.office||[]).map(doc=>{
    const fmt=OFFICE.find(([k])=>k===doc.kind);
    const b=quick(doc.title,fmt?.[1]||doc.kind,'file',async()=>{await api('office-open',{id:doc.id});toast('已交给办公编辑器继续编辑。');});return b;
  }));
  if(!(state.office||[]).length)$('office-history-cards').append(el('p','empty','暂无办公文档。'));
}
async function reload(){state=await api('state');paint();}
function editorAsset(){
 const path='work/'+current.id;
 $('art').src=path+'.svg?v='+current.rev;
 const formats=['html','pdf','png','svg',...(current.kind==='slide'?['pptx']:[]),...(current.kind==='motion'?['mp4']:[])];
 $('downloads').replaceChildren(...formats.map(fmt=>{const a=el('a','text-btn',fmt.toUpperCase()+' ↓');a.href=path+'.'+fmt;a.download='papyrus.'+fmt;return a;}));
}
function edit(j){
 current=j;change('editor');$('project-title').textContent=j.title;
 $('title-field').value=j.title;$('sub-field').value=j.sub;
 $('theme-field').replaceChildren(...state.systems.map(t=>new Option(t.name,t.id)));$('theme-field').value=j.theme;
 $('primary-field').value=j.primary;$('accent-field').value=j.accent;
 for(const [k,v] of Object.entries({art_scale:100,art_shift:0,motion_strength:13}))$(k).value=j[k]??v;
 $('motion_controls').hidden=j.kind!=='motion';
 editorAsset();
}
$('theme-field').onchange=()=>{const t=state.systems.find(t=>t.id===$('theme-field').value);$('primary-field').value=t.primary;$('accent-field').value=t.accent;};
async function make(kind,theme='ming',token={}){const j=await api('new',{kind,theme,...token});await reload();edit(j);}
function pane(open){$('assistant').hidden=!open;document.body.classList.toggle('agent-open',open);$('toggle-agent').setAttribute('aria-expanded',String(open));if(open)$('prompt').focus();}
function log(text,user=false){$('chat-log').append(el('div','bubble '+(user?'user-msg':'assistant-msg'),text));$('chat-log').scrollTop=$('chat-log').scrollHeight;}
async function send(message){
 pane(true);log(message,true);
 $('proposal').hidden=true;
 const b=$('chat-form').querySelector('button');b.disabled=true;
 try{
   originDoc=view==='editor'?current:null;
   const attach=!!originDoc&&$('attach-context').checked;
   const r=await api('chat',{message,attach,id:attach?originDoc.id:undefined});
   log(r.reply||'这次没有返回文字。');suggestion=r.proposal;
   if(suggestion){
     const p=$('proposal'),b=el('button','solid','确认新建设计'),u=el('button','text-btn','应用到当前设计');
     b.onclick=guard(async()=>{b.disabled=true;const j=await api('new',suggestion);p.hidden=true;await reload();edit(j);});
     u.onclick=guard(async()=>{u.disabled=true;const j=await api('revise',{id:originDoc.id,rev:originDoc.rev,document:suggestion});p.hidden=true;await reload();edit(j);});
     p.replaceChildren(el('b','',suggestion.title),el('p','',suggestion.sub),b);
     if(originDoc&&originDoc.kind===suggestion.kind&&attach)p.append(u);p.hidden=false;
   }
 }catch(e){log(e.message||'没有连上系统助手；没有生成内容。');}
 finally{b.disabled=false;}
}
$('home-chat').onsubmit=e=>{e.preventDefault();const q=$('home-prompt');send(q.value.trim());q.value='';};
$('chat-form').onsubmit=e=>{e.preventDefault();const q=$('prompt');send(q.value.trim());q.value='';};
$('toggle-agent').onclick=()=>pane($('assistant').hidden);
$('close-agent').onclick=()=>pane(false);
$('show-all').onclick=()=>change('projects');
for(const b of document.querySelectorAll('[data-page]'))b.onclick=()=>change(b.dataset.page);
$('new').onclick=()=>$('new-dialog').showModal();
async function createOffice(kind){
  if ($('new-dialog').open) $('new-dialog').close();
  await api('office',{kind});
  await reload();toast('已交给办公编辑器打开。');
}
for(const [kind,label,helper] of OFFICE){
  const direct=quick(label,helper,'file',()=>createOffice(kind));
  direct.classList.add('office-tile','type-'+kind);
  $('office-quick').append(direct);
  const b=el('button','text-btn',label);b.onclick=guard(()=>createOffice(kind));$('office-options').append(b);
}
for(const [k,[label,sub,i]] of Object.entries(ACT)){
 $('quick').append(quick(label,sub,i,()=>make(k)));
 const b=el('button','text-btn',label);b.onclick=guard(async()=>{$('new-dialog').close();await make(k);});$('design-options').append(b);
}
$('properties').onsubmit=e=>{e.preventDefault();guard(async()=>{const data=Object.fromEntries(new FormData(e.target));for(const k of ['art_scale','art_shift','motion_strength'])data[k]=Number(data[k]);const j=await api('revise',{id:current.id,rev:current.rev,document:data});await reload();edit(j);toast('已保存设计改动。');})();};
$('save-asset').onclick=guard(async()=>{await api('asset',{id:current.id});await reload();toast('已存入素材库。');});
$('design-file').onchange=guard(async e=>{const f=e.target.files[0];if(f){if(f.size>180000)throw Error('设计规则文件过大。');$('design-input').value=await f.text();}});
$('import-tokens').onclick=guard(async()=>make('poster','ming',await api('design',{markdown:$('design-input').value})));
$('od-list').onclick=guard(async()=>{const a=await api('od-list');$('od-choices').replaceChildren(...a.map(t=>{const b=el('button','text-btn',t.name);b.onclick=guard(async()=>make('poster','ming',await api('od-style',{id:t.id})));return b;}));});
guard(async()=>{await reload();for(const t of state.systems){
 const b=quick(t.name,'使用这套配色','brand',()=>make('poster',t.id));
 const dots=el('span','swatches');for(const c of [t.primary,t.accent]){const i=el('i');i.style.backgroundColor=c;dots.append(i);}b.firstChild.replaceWith(dots);$('theme-cards').append(b);
}})();
