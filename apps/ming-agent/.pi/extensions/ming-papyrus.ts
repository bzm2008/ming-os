import type { ExtensionAPI } from '@earendil-works/pi-coding-agent';
import { objectSchema, toolResult } from '../../lib/tasks.mjs';
import { requestPermission } from '../../lib/permissions.mjs';
import { available, callPapyrus } from '../../lib/papyrus.mjs';

const text = { type: 'string' };
const id = { type:'string', pattern:'^[a-f0-9]{32}$' };
const kind = { type:'string', enum:['docx','xlsx','pptx','pdf'] };
const schema = 'data_json is a JSON object. Word/PDF: {"blocks":[{"style":"heading|paragraph","text":"…"}]}; spreadsheet: {"columns":["…"],"rows":[[2]],"totals":[0]}; slides: {"slides":[{"title":"…","bullets":["…"]}]}.';

export default function (pi: ExtensionAPI) {
  if (!available()) return;
  pi.registerTool({
    name:'papyrus_list', label:'查看 Papyrus 文档', description:'List local Papyrus drafts by title. Asks before sharing titles with the assistant.',
    parameters:objectSchema({query:text}),
    async execute(_tool, {query}, signal, _progress, ctx) {
      if (!await requestPermission('papyrus.list', {path:'Papyrus 文档历史',query},ctx.cwd,signal)) throw new Error('未授权查看 Papyrus 历史。');
      return toolResult(await callPapyrus('list',{query},signal));
    },
  });
  pi.registerTool({
    name:'papyrus_read', label:'读取 Papyrus 草稿', description:'Read one local draft by ID after user approval. Use only for an explicitly requested draft.',
    parameters:objectSchema({id}),
    async execute(_tool, data, signal, _progress, ctx) {
      if (!await requestPermission('papyrus.read',{path:'Papyrus 草稿 '+data.id},ctx.cwd,signal)) throw new Error('未授权读取这份 Papyrus 草稿。');
      return toolResult(await callPapyrus('get',data,signal));
    },
  });
  pi.registerTool({
    name:'papyrus_create', label:'交给 Papyrus', description:'Create a new local Papyrus draft from structured content. Never replaces an existing file. '+schema,
    parameters:objectSchema({kind,title:text,data_json:text}),
    async execute(_tool, {kind,title,data_json}, signal, _progress, ctx) {
      if (!await requestPermission('papyrus.create',{path:'Papyrus 新草稿',kind,title},ctx.cwd,signal)) throw new Error('未授权在 Papyrus 中新建草稿。');
      return toolResult(await callPapyrus('create',{kind,title,data:JSON.parse(data_json)},signal));
    },
  });
  pi.registerTool({
    name:'papyrus_propose', label:'提交 Papyrus 修改建议', description:'Propose an edit for one revision. Only the user can apply it in Papyrus. '+schema,
    parameters:objectSchema({id,revision:{type:'integer'},title:text,data_json:text}),
    async execute(_tool, {id,revision,title,data_json}, signal, _progress, ctx) {
      if (!await requestPermission('papyrus.propose',{path:'Papyrus 草稿 '+id,revision,title},ctx.cwd,signal)) throw new Error('未授权提交修改建议。');
      return toolResult(await callPapyrus('propose',{id,revision,title,data:JSON.parse(data_json)},signal));
    },
  });
  pi.registerTool({
    name:'papyrus_export', label:'导出 Papyrus 文件', description:'Export a local draft by ID into the private Papyrus exports directory. No arbitrary destination.',
    parameters:objectSchema({id}),
    async execute(_tool, data, signal, _progress, ctx) {
      if (!await requestPermission('papyrus.export',{path:'Papyrus 草稿 '+data.id},ctx.cwd,signal)) throw new Error('未授权导出这份草稿。');
      return toolResult(await callPapyrus('export',data,signal));
    },
  });
}
