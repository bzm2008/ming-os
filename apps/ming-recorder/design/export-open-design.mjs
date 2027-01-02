// Requires Node 22+ with --experimental-transform-types and an official checkout.
// This is a developer-only reproducible design artifact, not a product dependency.
import {readFile, writeFile, stat} from 'node:fs/promises';
import {resolve, dirname} from 'node:path';
import {fileURLToPath, pathToFileURL} from 'node:url';
import {execFileSync} from 'node:child_process';

const upstream = process.argv[2];
const expected = 'de4359c6ee6b4f36f9585b7d6c146e26ccb7f2bf';
if (!upstream || execFileSync('git', ['-C', upstream, 'rev-parse', 'HEAD'], {encoding: 'utf8'}).trim() !== expected) {
  throw new Error('Pass a git checkout of the official OpenDesign commit ' + expected);
}
const here = dirname(fileURLToPath(import.meta.url));
const loader = relative => import(pathToFileURL(resolve(upstream, relative)).href);
const {parseDesignSystemProjectManifest} = await loader('design-systems/_schema/manifest.schema.ts');
const parsed = parseDesignSystemProjectManifest(await readFile(resolve(here, 'manifest.json'), 'utf8'));
if (!parsed.ok) throw new Error(parsed.errors.join('; '));
const {inlineRelativeAssets} = await loader('apps/daemon/src/inline-assets.ts');
const html = await readFile(resolve(here, 'components.html'), 'utf8');
const allowed = new Set(['tokens.css','preview.css']);
const exported = await inlineRelativeAssets(html, 'components.html', async path => {
  if (!allowed.has(path)) return null;
  const full = resolve(here, path);
  return { size:(await stat(full)).size, read:() => readFile(full, 'utf8') };
});
if (!exported.includes('data-od-inline-asset="tokens.css"') ||
    !exported.includes('data-od-inline-asset="preview.css"') || /<link |<script /i.test(exported)) {
  throw new Error('Expected both relative stylesheets inlined, with no runtime scripts/assets.');
}
await writeFile(resolve(here, 'recorder-preview.html'), exported, 'utf8');
