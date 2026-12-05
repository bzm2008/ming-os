import React from 'react';
import {AbsoluteFill,Audio,Composition,Easing,Img,OffthreadVideo,Sequence,interpolate,registerRoot,staticFile,useCurrentFrame} from 'remotion';
import './theme.css';
const fps=24, W=1920,H=1080;
const clip=(x,a,b)=>Math.max(a,Math.min(b,x));
const ease=Easing.bezier(.2,.72,.16,1);
const enter=(f,start=0,duration=18)=>interpolate(f,[start,start+duration],[0,1],{extrapolateLeft:'clamp',extrapolateRight:'clamp',easing:ease});
const fade=(f,len)=>Math.min(enter(f,0,10),1-enter(f,len-10,10));
const scene=[
{from:0,length:84,view:'Intro'},
{from:84,length:120,view:'Home'},
{from:204,length:56,view:'Excel'},
{from:260,length:181,view:'Word'},
{from:441,length:140,view:'Office'},
{from:581,length:124,view:'Design'},
{from:705,length:113,view:'Browser'},
{from:818,length:139,view:'Assistant'},
{from:957,length:99,view:'End'},
];
const total=1056;
const Icon=({kind='mark',size=32,stroke='currentColor'})=>{
 const content={mark:<><path d="M4 20V5h4l4 7 4-7h4v15"/><path d="M3 23h18"/></>,paper:<><path d="M5 3h10l4 4v14H5z"/><path d="M14 3v5h5M8 12h8m-8 4h6"/></>,word:<><path d="m3 6 3.6 12 5.4-9 5.4 9L21 6"/></>,excel:<><rect x="4" y="3" width="16" height="18" rx="2"/><path d="M4 9h16m-16 6h16M10 9v12m5-12v12"/></>,ppt:<><rect x="3" y="4" width="18" height="13" rx="2"/><path d="m7 21 5-4 5 4M7 13l3-3 3 2 4-5"/></>,pdf:<><path d="M6 3h9l4 4v14H6zM15 3v5h4M8 16q10-1 7-4t-5 7"/></>,spark:<><path d="M12 2c0 6 4 10 10 10-6 0-10 4-10 10 0-6-4-10-10-10 6 0 10-4 10-10Z"/></>,arrow:<path d="M3 12h17m-7-7 7 7-7 7"/>,check:<path d="m5 12 5 5 9-11"/>};
 return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke={stroke} strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">{content[kind]}</svg>;
};
const Format=({k,label})=><div className={'format format-'+k}><Icon kind={k} size={27}/>{label}</div>;
const Logo=({style,leaf=false})=><Img src={staticFile(leaf?'leaf.png':'browser-logo.png')} style={{objectFit:'contain',...style}}/>;
function Background({kind='paper',f=0}){
 return <AbsoluteFill className={'bg bg-'+kind}><div className="grain"/><div className="bloom" style={{transform:'translate('+Math.sin(f/140)*28+'px,'+Math.sin(f/100)*17+'px)'}}/><div className="gridlines"/></AbsoluteFill>;
}
function Mast({section,idx,dark=false}){
 return <div className={'mast'+(dark?' mast-dark':'')}><div className="signature"><span className="sig-icon"><Icon size={19}/></span>Ming OS</div><div className="mast-right"><span>{section}</span><i/>{idx}</div></div>;
}
const In=({f,d=0,dy=25,children,style})=>{const t=enter(f,d,19);return <div style={{opacity:t,transform:'translateY('+((1-t)*dy)+'px)',...style}}>{children}</div>;};
function Frame({src,video,start=0,f=0,style,fit='fill',rate=1,children}){
 return <div className="window" style={style}>
 {video?<OffthreadVideo muted src={staticFile(src)} trimBefore={start} playbackRate={rate} style={{width:'100%',height:'100%',objectFit:fit,display:'block'}}/>:<Img src={staticFile(src)} style={{width:'100%',height:'100%',objectFit:fit,display:'block'}}/>}
 {children}
 </div>;
}
function Title({f,k,title,desc,dark=false}){
 return <div className={'headline'+(dark?' ink-light':'')}><In f={f}><div className="eyebrow"><span/>{k}</div></In><In f={f} d={3}><h2>{title}</h2></In>{desc&&<In f={f} d={8}><p>{desc}</p></In>}</div>;
}
const Evidence=({children='产品实录'})=><div className="evidence"><span/>{children}</div>;
function Orbit({f}){
 return <svg viewBox="0 0 800 800" className="orbit" style={{transform:'rotate('+(-12+Math.sin(f*.022)*7)+'deg)'}} aria-hidden>
 <defs><linearGradient id="orbit" x1=".1" y1="0" x2=".9" y2="1"><stop stopColor="#9ed2ba" stopOpacity=".08"/><stop offset=".54" stopColor="#9ed2ba" stopOpacity=".7"/><stop offset="1" stopColor="#9ed2ba" stopOpacity=".08"/></linearGradient></defs>
 {[0,1,2,3].map(i=><ellipse key={i} cx={400} cy={400} rx={310+i*34} ry={160+i*29} fill="none" stroke="url(#orbit)" strokeWidth="1.4" transform={'rotate('+(i*11-13)+' 400 400)'} />)}
 {[0,1,2].map((i)=>{let u=.25+i*1.78+f*.009;return <circle key={i} cx={400+Math.cos(u)*(310+i*34)} cy={400+Math.sin(u)*(160+i*29)} r={i===1?5:3} fill={i===1?'#c6f6d2':'#95cbb2'} />})}
 </svg>;
}
function Intro({f}){
 return <><Background kind="deep" f={f}/><Mast section="双应用产品短片" idx="01 / 02" dark/>
 <div className="intro-copy"><In f={f}><div className="eyebrow"><span/>面向 Ming OS 用户</div></In><In f={f} d={6}><h1>从灵感<br/>到下一步。</h1></In><In f={f} d={15}><p>Papyrus 办公工作台 <b>×</b> 若蘅浏览器</p></In></div>
 <div className="intro-art"><Orbit f={f}/><In f={f} d={5} dy={43} style={{position:'absolute',left:64,top:286}}><div className="hero-asset paper-tile"><Icon kind="paper" size={171}/></div></In><In f={f} d={12} dy={30} style={{position:'absolute',left:350,top:358}}><div className="hero-asset browser-tile"><Logo style={{width:294,height:294}}/></div></In><In f={f} d={19} style={{position:'absolute',left:565,top:248}}><div className="tiny-flare"><Icon kind="spark" size={60}/></div></In></div>
 <div className="index-foot"><span>产品预览</span><span>OFFICE / DESIGN / WEB</span></div></>;
}
function Home({f}){
 return <><Background f={f}/><Mast section="Papyrus 办公工作台" idx="01 / 02"/><Title f={f} k="办公 · 01" title={<>四种文件，<br/>一个入口</>} desc="打开 Papyrus，新建常用文档，也能接着编辑历史文件。"/>
 <In f={f} d={7} style={{position:'absolute',left:620,top:201}}><Frame src="fresh-home.mp4" video f={f} start={22} style={{width:1210,height:690}}/></In>
 <div className="format-grid">{[['word','Word'],['ppt','PPT'],['excel','Excel'],['pdf','PDF']].map(([k,label],i)=><In key={k} f={f} d={11+i*4}><Format k={k} label={label}/></In>)}</div>
 <Evidence/><div className="footerline"><b>新建 / 最近文档</b><span>熟悉的操作，不必重新学。</span></div></>;
}
function Excel({f}){
 return <><Background kind="mint" f={f}/><Mast section="Papyrus 办公工作台" idx="01 / 02"/><Title f={f} k="表格" title={<>日常表格，<br/>照常编辑</>} desc="熟悉的单元格、工具栏和格式设置。"/>
 <In f={f} d={2} style={{position:'absolute',left:682,top:175}}><Frame src="office-1.mp4" video start={5} style={{width:1130,height:705}}/></In>
 <Evidence/><div className="footerline"><b>Excel</b><span>编辑原有工作表，或从空白开始。</span></div></>;
}
function Word({f}){
 const after=f>=144,label=f<83?'选中文字，打开文档助手':f<144?'查看 AI 的改写建议':'确认后，改写回到原文';
 return <><Background kind="deep" f={f}/><Mast section="Papyrus 文档助手" idx="01 / 02" dark/><Title f={f} k="AI · 改写实录" title="用 AI 把段落改成标题" desc="选中段落，在侧栏提出要求。看过建议，再决定要不要应用。" dark/>
 <In f={f} d={8} style={{position:'absolute',left:432,top:337}}><Frame src="word-raw.mp4" video start={60} rate={1.17} style={{width:1386,height:631}} fit="cover">
   {f>=26&&f<144&&<div className="target" style={{left:872,top:149,width:412,height:374,opacity:enter(f,26,15)*.85}}/>}
   {after&&<div className="verified" style={{opacity:enter(f,144,14)}}><Icon kind="check" size={20}/>已替换为「周末春日市集活动」</div>}
 </Frame></In>
 <div className="steps">{['选中原文','查看建议','确认应用'].map((x,i)=><div key={x} className={(i===(f<83?0:f<144?1:2)?' is-active':'')}><em>0{i+1}</em>{x}</div>)}</div>
 <div className="proof-note">{label}</div></>;
}
function Office({f}){
 let pdf=f>=71;const local=pdf?f-71:f;
 return <><Background kind="mint" f={f}/><Mast section="Papyrus 文档助手" idx="01 / 02"/>
 <Title f={f} k="AI · 办公实录" title={pdf?'给 PDF 加批注':'给 PPT 补一段'} desc={pdf?'从侧栏生成批注，确认后写到页面。':'从侧栏生成内容，插入可编辑的文本框。'}/>
 <div className="office-tabs"><Format k="ppt" label="PPT"/><Format k="pdf" label="PDF"/></div>
 <In key={pdf?'pdf':'ppt'} f={local+5} dy={12} style={{position:'absolute',left:680,top:169}}>
 <Frame src={pdf?'pdf-raw.mp4':'slide-raw.mp4'} video key={pdf?'pdf':'ppt'} start={pdf?195:177} style={{width:1130,height:680}} fit="cover"/></In>
 <Evidence/><div className="footerline"><b>AI 侧栏</b><span>建议由 AI 生成，修改由你确认。</span></div></>;
}
function Design({f}){
 return <><Background f={f}/><Mast section="Papyrus 设计工作台" idx="01 / 02"/><Title f={f} k="设计 · 02" title={<>做文档，<br/>也做设计</>} desc="用设计系统保持风格一致，从品牌物料到演示，稿子生成后还能继续细调。"/>
 <In f={f} d={5} style={{position:'absolute',left:640,top:177}}><Frame src="fresh-design.mp4" video start={59} style={{width:1180,height:670}}/></In>
 <div className="export-row">{['HTML','PDF','PNG'].map((s,i)=><In f={f} d={12+i*4} key={s}><span>{s}</span></In>)}</div><Evidence/><div className="footerline"><b>设计系统 / 可编辑设计稿</b><span>把好用的图形与物料留在素材库。</span></div></>;
}
function Browser({f}){
 const a=enter(f,11,15);
 return <><Background kind="mint" f={f}/><Mast section="若蘅浏览器" idx="02 / 02"/><div className="product-icon"><Logo style={{width:114,height:114}}/></div>
 <div className="browser-title"><Title f={f} k="若蘅浏览器" title={<>简洁一点，<br/>浏览更轻。</>} desc="搜索框、常用网站和个人收藏，打开就能用。"/></div>
 <In f={f} d={6} style={{position:'absolute',left:664,top:164}}><Frame src="browser-home.png" style={{width:1148,height:758}}><div style={{position:'absolute',inset:0,opacity:a}}><div className="ring" style={{left:285,top:288}}/></div></Frame></In>
 <Evidence>浏览器实机界面</Evidence><div className="footerline"><b>统一起始页 / 新标签页</b><span>轻量设计，不把主界面塞满。</span></div></>;
}
function Assistant({f}){
 return <><Background kind="cool" f={f}/><Mast section="若蘅浏览器 · 网页助手" idx="02 / 02"/>
 <Title f={f} k="AI · 网页助手" title="边浏览，边问若蘅" desc="点搜索框左侧的叶子图标，即可唤起侧栏。"/>
 <In f={f} d={5} style={{position:'absolute',left:96,top:324}}><Frame src="browser-ai.png" style={{width:1106,height:650,objectFit:'cover'}} fit="cover"/></In>
 <div className="browser-features">{[['总结网页','先看要点，再展开读。'],['对着页面提问','围绕眼前的网页继续追问。'],['改写网页文字','先预览建议，确认才替换。']].map(([title,desc],i)=><In key={title} f={f} d={15+i*9}><div className="feature"><Icon kind={i===2?'word':i===1?'spark':'paper'} size={29}/><div><b>{title}</b><p>{desc}</p></div></div></In>)}</div>
 <div className="proof-note browser-proof">浏览器实机界面</div></>;
}
function End({f}){
 return <><Background kind="deep" f={f}/><Mast section="双应用产品短片" idx="MING OS" dark/><div className="end-orbit"><Orbit f={f}/></div>
 <div className="end-copy"><In f={f}><div className="duo-lockup"><span className="end-app"><Icon kind="paper" size={34}/>Papyrus</span><i/><span className="end-app"><Logo style={{width:55,height:55}}/>若蘅浏览器</span></div></In><In f={f} d={8}><h1>办公创作，<br/>轻松浏览。</h1></In><In f={f} d={17}><p>为 Ming OS 的日常工作而设计。</p></In></div>
 <div className="index-foot"><span>产品预览 · 功能以实际版本为准</span><span>MING OS</span></div></>;
}
const Views={Intro,Home,Excel,Word,Office,Design,Browser,Assistant,End};
const Shot=({name,length})=>{ const f=useCurrentFrame(),V=Views[name];return <AbsoluteFill style={{opacity:1}}><V f={f}/></AbsoluteFill>;};
function Duo(){return <AbsoluteFill style={{background:'#132b23'}}><Audio src={staticFile('score.wav')} volume={.67}/>{scene.map(s=><Sequence key={s.view} from={s.from} durationInFrames={s.length} name={s.view}><Shot name={s.view} length={s.length}/></Sequence>)}</AbsoluteFill>;}
registerRoot(()=> <Composition id="MingDuo" component={Duo} fps={fps} width={W} height={H} durationInFrames={total}/>);
