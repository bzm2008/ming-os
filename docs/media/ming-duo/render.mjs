import os from 'node:os';
import {syncBuiltinESMExports} from 'node:module';
// In a sandbox with no interface enumeration, advertise loopback only. Chrome
// and Remotion still use the ordinary local HTTP render server.
try { os.networkInterfaces(); }
catch (error) {
  if (error.syscall !== 'uv_interface_addresses') throw error;
  os.networkInterfaces=()=>({lo:[{address:'127.0.0.1',netmask:'255.0.0.0',family:'IPv4',mac:'00:00:00:00:00:00',internal:true,cidr:'127.0.0.1/8'}]});
  syncBuiltinESMExports();
}
const {bundle}=await import('@remotion/bundler');
const {renderMedia,renderStill,selectComposition}=await import('@remotion/renderer');
import {resolve} from 'node:path';
import {mkdir} from 'node:fs/promises';
const out=resolve(process.env.PROMO_OUT || 'out');
await mkdir(out,{recursive:true});
const browserExecutable=process.env.CHROMIUM;
const server=await bundle({entryPoint:resolve('src/index.jsx'),publicDir:resolve('public'),onProgress:p=>{if(p===100)console.log('bundle done');}});
const c=await selectComposition({serveUrl:server,id:'MingDuo',browserExecutable,logLevel:'warn'});
const sample=process.argv.includes('--stills');
if(sample){
 for(const time of [1.6,6,9.1,13,17,20,22,27,32,37,42]){
   const frame=Math.round(time*c.fps);
   await renderStill({serveUrl:server,composition:c,browserExecutable,frame,output:resolve(out,'qa-'+time+'.png'),timeoutInMilliseconds:30000,logLevel:'warn'});
   console.log('still',time);
 }
} else {
 await renderMedia({serveUrl:server,composition:c,browserExecutable,codec:'h264',audioCodec:'aac',crf:19,audioBitrate:'160k',x264Preset:'veryfast',concurrency:4,timeoutInMilliseconds:60000,outputLocation:resolve(out,'Ming OS｜Papyrus 与若蘅浏览器.mp4'),onProgress:p=>{if(p.renderedFrames%120===0)console.log('progress',p.renderedFrames,p.encodedFrames);},logLevel:'warn'});
}
console.log('composition',JSON.stringify({fps:c.fps,seconds:c.durationInFrames/c.fps,width:c.width,height:c.height}));
