export const actions = Object.freeze({
  wordRewrite: {kind:'word', label:'改写选中文字', hint:'改写后的文字'},
  wordSize: {kind:'word', label:'设置选中文字的字号', hint:'例如：18'},
  wordBold: {kind:'word', label:'加粗选中文字', hint:''},
  cellSize: {kind:'cell', label:'设置选中单元格的字号', hint:'例如：14'},
  cellNumber:{kind:'cell', label:'填写选中的单个单元格', hint:'例如：3500（只接受数值）'},
  slideBox:{kind:'slide', label:'在当前幻灯片插入文本框', hint:'输入要插入的文字'},
  pdfNote:{kind:'pdf', label:'在当前 PDF 页添加便签', hint:'输入批注内容'}
});

export function validate(kind, action, value) {
  if (!Object.hasOwn(actions, action) || actions[action].kind !== kind) throw Error('当前编辑器不支持这项操作。');
  if (action === 'wordBold') return null;
  if (action === 'wordSize' || action === 'cellSize') {
    if (typeof value !== 'number' && !(typeof value === 'string' && /^\d{1,2}(?:\.5)?$/.test(value.trim()))) throw Error('字号请输入 6 到 96 磅。');
    const number = Number(value);
    if (number < 6 || number > 96 || !Number.isFinite(number) || (action === 'wordSize' ? number * 2 % 1 !== 0 : !Number.isInteger(number))) throw Error('字号请输入 6 到 96 磅；表格只支持整数。');
    return number;
  }
  if (action === 'cellNumber') {
    if (typeof value !== 'number' && !(typeof value === 'string' && /^[+-]?\d+(?:\.\d+)?$/.test(value.trim()))) throw Error('这里只能填写数字，不能执行公式。');
    const number = Number(value);
    if (!Number.isFinite(number) || Math.abs(number) > 1e12) throw Error('数值超出范围。');
    return number;
  }
  if (typeof value !== 'string' || !value.trim() || value.trim().length > 600 || /[\x00-\x08\x0B-\x1F\x7F]/.test(value)) throw Error('请输入 1 到 600 字的正文。');
  return value.trim();
}

// Serialized into the native document context by the official plugin API.
// No plugin or model input is treated as code; only this fixed dispatcher is executed.
export function inEditor() {
  const msg = Asc.scope.papyrusOperation;
  function check(value) { if (value === false) throw new Error('拒绝'); }
  function snapshot(target, name, display) {
    const value = Array.isArray(target) ? target : [target];
    return {fingerprint:JSON.stringify(value), name, display};
  }
  try {
    let now, run;
    if (msg.action === 'wordSize' || msg.action === 'wordBold' || msg.action === 'wordRewrite') {
      const range = Api.GetDocument().GetRangeBySelect();
      const text = range && range.GetText();
      if (!text || !text.trim() || text.length > 12000) return {error:'请先选中文字，选区不超过一万二千字。'};
      now = snapshot([range.GetStartPos(), range.GetEndPos(), text], '当前文字选区', text.slice(0,320));
      run = () => {
        if (msg.action==='wordRewrite') {
          const paragraphs = range.GetAllParagraphs();
          if (paragraphs.length !== 1 || paragraphs[0].GetText().trim() !== text.trim())
            throw new Error('本次只支持改写完整的一段，请重新选择。');
          const paragraph = paragraphs[0];
          paragraph.SetText(msg.value);
          if (paragraph.GetText().trim() !== msg.value.trim()) throw new Error('没有在编辑器里读回新正文。');
          return true;
        }
        return msg.action==='wordSize' ? range.SetFontSize(msg.value*2) : range.SetBold(true);
      };
    } else if (msg.action === 'cellSize' || msg.action === 'cellNumber') {
      const sheet = Api.GetActiveSheet();
      const range = Api.GetSelection();
      const address = range.GetAddress(true,true,'xlA1',false);
      if (!/^\$[A-Z]{1,3}\$\d+(?::\$[A-Z]{1,3}\$\d+)?$/.test(address)) return {error:'请选择一个连续的单元格区域。'};
      const ends = address.replace(/\$/g,'').split(':');
      const cell = s => {const m=/^([A-Z]+)(\d+)$/.exec(s); return [[...m[1]].reduce((n,c)=>n*26+c.charCodeAt(0)-64,0), Number(m[2])];};
      const from=cell(ends[0]), to=cell(ends.at(-1));
      if ((Math.abs(to[0]-from[0])+1)*(Math.abs(to[1]-from[1])+1)>2000) return {error:'一次最多编辑两千个单元格。'};
      if (msg.action === 'cellNumber' && ends.length !== 1 && ends[0] !== ends[1]) return {error:'填写数值时只能选择一个单元格。'};
      const value = msg.action === 'cellNumber' ? range.GetValue() : null;
      const formula = msg.action === 'cellNumber' ? range.GetFormula() : null;
      if (typeof formula === 'string' && formula.startsWith('=')) return {error:'此单元格已有公式，不会用数字覆盖。'};
      now = snapshot([sheet.GetName(), address, value, formula], sheet.GetName()+' · '+address, msg.action === 'cellNumber' ? String(value ?? '') : '');
      run = () => msg.action === 'cellSize' ? range.SetFontSize(msg.value) : range.SetValue(msg.value);
    } else if (msg.action === 'slideBox') {
      const deck = Api.GetPresentation();
      const slide = deck.GetCurrentSlide();
      if (!slide) return {error:'没有可编辑的幻灯片。'};
      const index = slide.GetSlideIndex();
      const shapes = slide.GetAllShapes();
      now = snapshot([index, slidesCount(deck), shapes.map(shape => [shape.GetName?.()||'',shape.GetDocContent?.()?.GetText?.()||''])], '第 '+(index+1)+' 张幻灯片', '');
      run = () => {
        const box = Api.CreateShape('rect', 4800000, 940000, Api.CreateNoFill(), Api.CreateStroke(0, Api.CreateNoFill()));
        box.SetPosition(900000,3550000);
        const paragraph = box.GetDocContent().GetElement(0);
        const snippet = Api.CreateRun();
        snippet.AddText(msg.value);
        snippet.SetBold(true);
        snippet.SetFontSize(58);
        snippet.SetColor(Api.HexColor('#214D39'));
        paragraph.AddElement(snippet);
        return slide.AddObject(box);
      };
    } else if (msg.action === 'pdfNote') {
      const page = Api.GetDocument().GetPage(msg.page);
      if (!page) return {error:'当前 PDF 页不可编辑。'};
      now = snapshot([msg.page], '第 '+(msg.page+1)+' 页', '');
      run = () => {
        const note = Api.CreateTextAnnot([24, 24, 48, 48]);
        note.SetContents(msg.value);
        return page.AddObject(note);
      };
    } else {
      return {error:'没有已登记的编辑操作。'};
    }
    if (typeof run !== 'function') return {error:'当前引擎没有公开这项操作。'};
    if (!msg.expected) return {target:now};
    if (msg.expected !== now.fingerprint) return {error:'选区或目标已变化，未写入。请重新预览。'};
    check(run());
    return {applied:true};
  } catch (error) {
    return {error:'编辑器未执行：'+(error?.message || '请检查是否可编辑。')};
  }

  function slidesCount(deck) { return deck.GetSlidesCount(); }
}

function call(fn, ms=4500) {
  return new Promise((resolve,reject) => {
    const timer=setTimeout(()=>reject(Error('编辑器没有返回结果。请先检查文档，不要重复应用。')),ms);
    try {fn(value=>{clearTimeout(timer);resolve(value);});}
    catch (_) {clearTimeout(timer);reject(Error('无法调用当前编辑器。'));}
  });
}

export function createOfficeFlow(plugin, asc, kind = plugin.info?.editorType) {
  let pending=null, busy=false;
  async function roundtrip(payload) {
    if (busy) throw Error('操作还未完成。');
    busy=true;
    try {
      if (payload.action === 'pdfNote') {
        const page=await call(done=>plugin.executeMethod('GetCurrentPage',[],done));
        if (!Number.isInteger(page) || page<0) throw Error('无法确定当前 PDF 页。');
        payload.page=page;
      }
      asc.scope={papyrusOperation:payload};
      const result=await call(done=>plugin.callCommand(inEditor,false,Boolean(payload.expected),done));
      if (result?.error) throw Error(result.error);
      if (!result) throw Error('当前版本没有返回编辑结果。');
      return result;
    } finally {busy=false;}
  }
  return {
    async target(action) {
      if (!Object.hasOwn(actions,action) || actions[action].kind!==kind) throw Error('当前编辑器不支持这项操作。');
      const result=await roundtrip({action});
      if (!result.target?.fingerprint) throw Error('无法识别当前编辑目标。');
      return result.target;
    },
    async preview(action,value,originalTarget) {
      pending=null;
      const data={action,value:validate(kind,action,value)};
      const result=await roundtrip({...data});
      if (!result.target?.fingerprint) throw Error('无法识别当前编辑目标。');
      if(originalTarget && originalTarget!==result.target.fingerprint) throw Error('生成期间选区或页面已变化，没有写入。');
      pending={...data, expected:result.target.fingerprint};
      return {name:result.target.name, display:result.target.display, value:data.value, label:actions[action].label};
    },
    async apply() {
      if (!pending) throw Error('请先生成预览。');
      if (validate(kind,pending.action,pending.value) !== pending.value) throw Error('编辑类型或内容已变化。');
      const action=pending;
      pending=null;
      const result=await roundtrip(action);
      if (result.applied !== true) throw Error('未收到写入确认，请检查文档。');
    },
    clear() {pending=null;}
  };
}
