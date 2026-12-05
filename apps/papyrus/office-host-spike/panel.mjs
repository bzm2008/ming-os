import {actions,createOfficeFlow} from './commands.mjs';
const $=id=>document.getElementById(id);
const asc=window.Asc;
const plugin=asc?.plugin;
let flow=null;
const report=message=>{$('status').textContent=message;};
function invalidate() {
  flow?.clear();
  $('result').value='';
  $('apply').disabled=true;
}
function refresh() {
  invalidate();
  const hint=actions[$('action').value]?.hint;
  $('value').placeholder=hint || '';
  $('value').disabled=!hint;
  $('value').hidden=!hint;
  $('value-label').hidden=!hint;
}
function lock(yes) {
  $('action').disabled=yes || !flow;
  $('value').disabled=yes || !actions[$('action').value]?.hint;
  $('preview').disabled=yes || !flow;
}
if (plugin) {
  plugin.init=()=>{
    const options=Object.entries(actions).filter(([,def])=>def.kind===plugin.info.editorType);
    $('action').replaceChildren(...options.map(([action,def])=>new Option(def.label,action)));
    flow=options.length ? createOfficeFlow(plugin,asc) : null;
    lock(false);refresh();
    report(flow ? '已连接。可预览当前编辑器支持的试验操作。' : '当前编辑器没有已接入的操作。');
  };
} else report('请在办公编辑器里打开此栏。');
$('action').addEventListener('change',refresh);
$('value').addEventListener('input',invalidate);
$('preview').addEventListener('click',async()=>{
  invalidate();lock(true);
  try {
    const result=await flow.preview($('action').value,$('value').value);
    $('result').value=['目标：'+result.name,'操作：'+result.label,result.display ? '原内容：'+result.display : '',result.value !== null ? '设置为：'+result.value : ''].filter(Boolean).join('\n');
    $('apply').disabled=false;
    report('尚未修改文档。核对目标后点「确认应用到文档」。');
  } catch(error) {report(error.message);}
  finally {lock(false);}
});
$('apply').addEventListener('click',async()=>{
  $('apply').disabled=true;lock(true);
  try {await flow.apply();report('编辑器已确认应用。可在编辑器中撤销，或手动保存文件。');}
  catch(error){report(error.message);}
  finally {lock(false);}
});

$('hide').addEventListener('click',()=>plugin?.executeCommand?.('close',''));
