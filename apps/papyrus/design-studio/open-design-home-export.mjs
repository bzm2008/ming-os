/** Export a read-only Papyrus homepage layout with OpenDesign's HTML inlining engine. */
import {createHash} from 'node:crypto';
import {readFile,writeFile} from 'node:fs/promises';
import {resolve} from 'node:path';
import {pathToFileURL} from 'node:url';
const [upstream, input, output] = process.argv.slice(2);
if (!upstream || !input || !output) throw Error('用法：node --experimental-transform-types open-design-home-export.mjs OpenDesign目录 首页快照.html 导出.html');
const modulePath=resolve(upstream,'apps/daemon/src/inline-assets.ts');
const vendor=await readFile(modulePath);
const expected='69a993d406df9f717c59bc6902874f394c68bed3f64d38084c970f8e7a69822b';
if(createHash('sha256').update(vendor).digest('hex')!==expected)throw Error('该 OpenDesign 导出模块不是已核对版本。');
const {inlineRelativeAssets}=await import(pathToFileURL(modulePath).href);
const css=await readFile(new URL('static/studio.css',import.meta.url),'utf8');
const html=await readFile(input,'utf8');
const result=await inlineRelativeAssets(html,'index.html', async name=>name==='studio.css'?{size:Buffer.byteLength(css),read:async()=>css}:null);
if(!result.includes('<style')||result.includes('href="studio.css"'))throw Error('OpenDesign 没有完成内联导出。');
await writeFile(output,result);
console.log('交由真实 OpenDesign HTML 内联引擎导出：'+Buffer.byteLength(result)+' 字节');
