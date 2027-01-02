/** CI only. Node adapter for the real privileged main-process functions. No renderer or cloud. */
import { workflowDesk, receiveCitation } from '../../../apps/ming-agent/lib/workflow.mjs';
import { existsSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import assert from 'node:assert/strict';
assert.ok(existsSync('/.dockerenv') && process.getuid() > 0 && process.env.HOME.startsWith('/tmp/ming-workflow.'));
assert.deepEqual(process.argv.slice(2),['--ming-citation-stdin']);
const record=receiveCitation();
const stages=[];
const desk=workflowDesk({
  changed(){stages.push(desk.snapshot()[0]?.phase);},
  choosePath:async()=>join(process.env.HOME,'result.docx')
});
const id=desk.incoming(record);
await desk.run(id,'save');
const item=desk.snapshot()[0];
writeFileSync(join(process.env.HOME,'adapter.json'), JSON.stringify({phase:item.phase,stages,
  offline:item.provider==='offline',note:item.note}), {flag:'wx',mode:0o600});
