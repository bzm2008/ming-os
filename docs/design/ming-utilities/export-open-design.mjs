import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import {fileURLToPath,pathToFileURL} from 'node:url';
import assert from 'node:assert/strict';

const root=process.argv[2];
assert(root,'Pass the pinned official nexu-io/open-design checkout');
const project=path.dirname(fileURLToPath(import.meta.url));
const manifest=JSON.parse(await fs.readFile(path.join(project,'manifest.json'),'utf8'));
const upstream=await fs.readFile(path.join(root,'apps/daemon/src/design-systems/index.ts'),'utf8');
const start=upstream.indexOf('function isProjectManifest(');
const stop=upstream.indexOf('\nfunction summarize(',start);
assert(start>=0 && stop>start,'Official project manifest validator unexpectedly changed');
const temp=await fs.mkdtemp(path.join(os.tmpdir(),'ming-utilities-design-'));
try {
  const validator=path.join(temp,'verify.mts');
  await fs.writeFile(validator,'export '+upstream.slice(start,stop));
  const {isProjectManifest}=await import(pathToFileURL(validator));
  assert(isProjectManifest(manifest,'ming-utilities'),'Invalid OpenDesign manifest');
  const {inlineRelativeAssets}=await import(pathToFileURL(path.resolve(root,'apps/daemon/src/inline-assets.ts')));
  const html=await fs.readFile(path.join(project,'components.html'),'utf8');
  const result=await inlineRelativeAssets(html,'components.html',async rel=>{
    if (rel!=='tokens.css') return null;
    const css=await fs.readFile(path.join(project,rel),'utf8');
    return {size:Buffer.byteLength(css),read:async()=>css};
  });
  assert(!/<link\b|<script\b|url\s*\(|@import/i.test(result));
  assert.match(result,/--ink:/);
  await fs.writeFile(path.join(project,'utility-preview.html'),result);
} finally {
  await fs.rm(temp,{recursive:true,force:true});
}
