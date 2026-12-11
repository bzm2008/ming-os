import type { ExtensionAPI } from '@earendil-works/pi-coding-agent';
import { exportDocument, officeAvailable, officeTools } from '../../lib/office-export.mjs';
import { permissionDecision } from '../../lib/permissions.mjs';
import { objectSchema, toolResult } from '../../lib/tasks.mjs';

const blocks = {type: 'array', maxItems: 300, items: objectSchema({
  style: {type: 'string', enum: ['heading', 'paragraph']},
  text: {type: 'string', maxLength: 2500},
})};
const descriptions = {
  pdf: 'PDF report with headings and paragraphs.',
  docx: 'Editable Word document with headings and paragraphs.',
  pptx: 'Editable PowerPoint deck with a title and bullet points on each slide.',
  xlsx: 'Editable Excel workbook with headers, typed rows and optional zero-based columns to sum.',
};
const parameters = {
  pdf: {blocks},
  docx: {blocks},
  pptx: {slides: {type: 'array', minItems: 1, maxItems: 30, items: objectSchema({
    title: {type: 'string', maxLength: 100},
    bullets: {type: 'array', maxItems: 8, items: {type: 'string', maxLength: 160}},
  })}},
  xlsx: {
    columns: {type: 'array', minItems: 1, maxItems: 24, items: {type: 'string', maxLength: 120}},
    rows: {type: 'array', maxItems: 600, items: {type: 'array', maxItems: 24,
      items: {anyOf: [{type: 'string', maxLength: 350}, {type: 'number'}, {type: 'boolean'}, {type: 'null'}]}}},
    totals: {type: 'array', maxItems: 24, items: {type: 'integer', minimum: 0, maximum: 23}},
  },
};

export default function (pi: ExtensionAPI) {
  if (!officeAvailable()) return;
  for (const [kind, toolName] of Object.entries(officeTools)) {
    const titleField = {type: 'string', minLength: 1, maxLength: 100};
    const fields = parameters[kind];
    pi.registerTool({
      name: toolName, label: `生成 ${kind.toUpperCase()}`, executionMode: 'sequential',
      description: `Create a finished ${descriptions[kind]} After approval the file appears in Library → 产物. Use for a request to make a file.`,
      parameters: objectSchema({title: titleField, ...fields}, ['title', ...Object.keys(fields).filter(key => key !== 'totals')]),
      async execute(toolCallId, {title, ...data}, signal, _progress, ctx) {
        const detail = `${kind.toUpperCase()} · ${title}`;
        pi.events.emit('ming:approval', {toolCallId, toolName, status: 'waiting', detail});
        const status = await permissionDecision('document.create', {kind, title}, ctx.cwd, signal);
        pi.events.emit('ming:approval', {toolCallId, toolName, status, detail});
        if (status !== 'allowed') throw new Error(status === 'timeout' ? '文档生成授权已超时。' : '未授权生成办公文档。');
        return toolResult(await exportDocument({kind, title, data}, signal));
      },
    });
  }
}
