import { playModes, playModeLabels, randomOtherIndex } from './core/src/components/player/play-mode.mjs'
import { appendTracks, playNextTracks, moveTrack, capQueue } from './core/src/components/player/queue-ops.mjs'
import { QUEUE_LIMIT } from './core/src/server/user-data/types.mjs'
import { intent, search } from './intent.mjs'

const $ = id => document.getElementById(id)
const audio = $('audio'), root = document.documentElement
const systemDark = matchMedia('(prefers-color-scheme:dark)')
const media = navigator.mediaSession
const names = {allSources:'全部音乐',favorites:'我的收藏',folder:'文件夹',library:'本地音乐',recent:'最近播放',queue:'播放队列'}
let state, byId, prefs, queue = [], current, view = 'library', members = [], visible = [], page = 0
let lowMemory, version, noticeTimer, volumeTimer, lastPosition = 0, started, previousVolume = .62
let pendingPreview, pendingSeek, attempt=0, folder, refreshId=0
const remote=t=>t?.source==='jellyfin'
function reference(id) {
  return byId.get(id) || (id?.startsWith('jellyfin:') ?
    {id,source:'jellyfin',format:'',title:'原曲库未连接或曲目已移除',artist:'需重新连接原账户',locked:true}:undefined)
}
const songSource=t=>remote(t)?'Jellyfin':'本地'

function notice(message) {
  clearTimeout(noticeTimer)
  $('notice').textContent = message
  $('notice').hidden = false
  noticeTimer = setTimeout(()=>{ $('notice').hidden = true },4500)
}
window.addEventListener('unhandledrejection',e=>{notice(e.reason?.message || '操作未完成');e.preventDefault()})
async function call(action, data) {
  const response = await window.music.invoke(action,data)
  if (!response.ok) throw Error(response.message || '请重试')
  return response.value
}
function text(tag,content,cls='') {
  const el = document.createElement(tag)
  el.textContent = content
  el.className = cls
  return el
}
function symbol(key) {
  const icon = document.createElementNS('http://www.w3.org/2000/svg','svg')
  const use = document.createElementNS(icon.namespaceURI,'use')
  use.setAttribute('href','icons.svg#'+key)
  icon.setAttribute('aria-hidden','true')
  icon.append(use)
  return icon
}
function icon(el,key,label) {
  el.querySelector('svg')?.remove()
  el.prepend(symbol(key))
  if (label) {
    el.title = label
    el.setAttribute('aria-label',label)
  }
}
function button(label,handler,key) {
  const el = text('button',label)
  el.type = 'button'
  el.onclick = handler
  if (key) icon(el,key)
  return el
}
function time(value=0) {
  if (!Number.isFinite(value)) return '—'
  return Math.floor(value/60) + ':' + String(Math.floor(value%60)).padStart(2,'0')
}
function modal(title, options={}, setup=()=>{}) {
  if ($('dialog').open) return Promise.resolve(null)
  return new Promise(resolve=>{
    const body = $('body')
    body.replaceChildren()
    $('dialog-title').textContent = title
    $('confirm').textContent = options.ok || '确认'
    $('confirm').hidden = !options.ok
    $('close').textContent = options.ok ? '取消' : '关闭'
    let value = null
    const finish = result => {value=result; $('dialog').close()}
    const field = setup(body, finish)
    $('close').onclick = ()=>finish(null)
    $('form').onsubmit = e=>{
      e.preventDefault()
      if (!options.ok) return
      if (field && !field.value.trim()) {field.focus(); return}
      finish(field ? field.value.trim() : true)
    }
    $('dialog').onclose = ()=>{
      resolve(value)
      if (pendingPreview) {
        const next = pendingPreview
        pendingPreview = undefined
        setTimeout(()=>preview(next),0)
      }
    }
    $('dialog').showModal()
    field?.focus()
  })
}
async function choose(title,choices,help) {
  const answer = await modal(title,{},(body,finish)=>{
    if (help) body.append(text('p',help))
    for (const [label,run,key] of choices) {
      const el=button(label,()=>finish(run),key)
      body.append(el)
    }
  })
  if (answer) return answer()
}
const ask = (title,body,ok) => modal(title,{ok},el=>{el.append(text('p',body))})
function layout() {
  const width = innerWidth / parseFloat(getComputedStyle(root).fontSize)
  root.classList.toggle('compact',width<53)
  root.classList.toggle('narrow',width<27)
  $('search').placeholder=width<18?'搜索':'搜索歌曲、歌手或专辑'
}
function appearance() {
  root.classList.toggle('dark',prefs.theme === 'dark' || (prefs.theme === 'system' && systemDark.matches))
  root.dataset.scale = prefs.scale
  root.dataset.glass = prefs.glass === 'auto' ? (lowMemory?'off':'light') : prefs.glass
  icon($('mode'),prefs.mode,playModeLabels[prefs.mode])
  audio.volume = prefs.volume
  $('volume').value = prefs.volume*100
  icon($('mute'),prefs.volume?'volume':'mute',prefs.volume?'静音':'恢复音量')
  layout()
}
async function preference(change) {
  Object.assign(prefs,change)
  appearance()
  await call('prefs',change)
}
async function settings() {
  const answer = await modal('播放设置',{},(body,finish)=>{
    function option(label,key,pairs) {
      const wrap = text('label',label)
      const select = text('select','')
      select.id = 'setting-'+key
      for (const [value,name] of pairs) select.add(new Option(name,value,false,prefs[key]===value))
      select.onchange = ()=>preference({[key]:key==='scale'?Number(select.value):select.value})
      wrap.append(select)
      body.append(wrap)
    }
    option('主题','theme',[['system','跟随系统'],['light','浅色'],['dark','深色']])
    option('青玉玻璃','glass',[['auto',lowMemory?'自动 · 关闭透明':'自动 · 轻量'],['full','浮层磨砂'],['light','轻量渐变'],['off','关闭透明']])
    option('文字大小','scale',[100,125,150,175,200].map(n=>[n,n+'%']))
    option('播放模式','mode',playModes.map(m=>[m,playModeLabels[m]]))
    const wrap = text('label','音量')
    const volume = $('volume').cloneNode()
    volume.id='setting-volume'
    volume.value=prefs.volume*100
    volume.oninput=()=>adjustVolume(volume.value/100)
    wrap.append(volume)
    body.append(wrap,button('从 CoCo Music 导入',()=>finish(migrate),'album'),
      text('p','Ctrl K 搜索 · Ctrl O 打开 · 空格暂停或继续 · Ctrl ← / → 切歌 · Ctrl + / − 调整文字 · Ctrl , 设置'),
      text('p','听岚音乐 '+version+' · 基于 markcxx 的 CoCo Music 0.1.8 修改。GPL-3.0-only，按原样提供，不作担保。'))
  })
  if (answer) await answer()
}
async function migrate() {
  if (!await ask('从 CoCo Music 导入','先在听岚导入同一位置的音频，再退出 CoCo Music。请选择原版 coco.db 或 preferences.json，可多选。只匹配本地歌单、主题、音量和模式，不导入账户或网络内容。','选择文件')) return
  const plan = await call('migrate')
  if (!plan) return
  const fields = {theme:'主题',mode:'播放模式',volume:'音量'}
  const summary = Object.keys(plan.prefs).map(key=>fields[key]).join('、')
  const accepted = await modal('检查导入内容',{ok:summary || plan.playlists.length?'确认导入':''},body=>{
    body.append(text('p','新建 '+plan.playlists.length+' 个歌单，跳过 '+plan.skipped+' 首未匹配的曲目。已有歌单保留。'+(summary?'将替换当前的'+summary+'。':'')))
    const ol = text('ol','')
    for (const p of plan.playlists) ol.append(text('li',p.name+' · '+p.count+' 首'))
    body.append(ol)
  })
  await call('applyMigration',{token:plan.token,confirmed:accepted===true})
  if (accepted) {await refresh();prefs=state.prefs;appearance();notice('已导入，原版资料保持不变')}
}
function navigation() {
  const lists = $('lists')
  lists.replaceChildren()
  for (const {id,name,trackCount} of state.playlists) {
    const item=button('',()=>navigate(id),'album')
    item.append(text('span',name))
    item.dataset.view=id
    item.title=name+' · '+trackCount+' 首'
    lists.append(item)
  }
  for (const item of document.querySelectorAll('[data-view]')) {
    if (item.dataset.view === view && !$('search').value) item.setAttribute('aria-current','page')
    else item.removeAttribute('aria-current')
  }
}
const phaseNames={disconnected:'未连接',confirming:'等待确认',pairing:'等待配对',loading:'正在读取',connected:'已连接',offline:'上次请求失败'}
async function connect() {
  const server=await modal('连接 Jellyfin',{ok:'检查授权范围'},body=>{
    const input=text('input','')
    input.type='url'
    input.placeholder='https://music.example.org'
    input.autocomplete='off'
    input.maxLength=300
    input.required=true
    input.setAttribute('aria-label','个人服务器 HTTPS 地址')
    body.append(text('p','仅用于你获准播放的私人音乐库。请填写受信任的 HTTPS 地址，使用快速连接。不要填写密码或访问令牌。'),input)
    return input
  })
  if (!server) return
  await call('connect',server)
  await refresh()
  if (state.sources.phase==='connected') await navigate('allSources')
}
async function manageSources() {
  const source=state.sources
  const result=await modal('音乐来源',{},(body,finish)=>{
    const action=(label,run,id)=>{
      const b=button(label,()=>finish(run))
      if (id) b.id=id
      body.append(b)
    }
    body.append(text('h3','本地音乐 · '+state.library.length+' 首'),
      text('p','只读取你导入的文件和文件夹。外接盘重新挂载或文件变化后，请重新导入。'))
    action('导入音乐文件夹',()=>pickFiles('folder'),'add-folder')
    for (const entry of state.folders) action('浏览 · '+entry.name,()=>{folder=entry;return navigate('folder')})
    action('导入本地 M3U 歌单',importPlaylist,'import-list')
    body.append(text('h3','Jellyfin · '+phaseNames[source.phase]))
    if (source.phase==='disconnected') {
      body.append(text('p','个人自托管音乐库。每次连接都要授权，不自动重连。'))
      action('连接个人曲库',connect,'connect')
    } else {
      body.append(text('p',[source.account,source.server].filter(Boolean).join(' · ')),
        text('p',(source.playback?'已允许播放':'仅读取曲目')+' · '+source.count+' 首'+
        (source.limited?' · 已达读取上限':'')+(source.skipped?' · 跳过 '+source.skipped+' 项':'')))
      if (source.account) {
        if (source.phase!=='loading') action('刷新曲库',()=>call('refreshSource'),'sync')
        action(source.playback?'撤销播放权限':'允许本次连接播放',()=>call('playback',!source.playback),'permission')
      }
      action('断开连接 / 切换账户',()=>call('disconnect'),'disconnect')
      body.append(text('p','断开后停止此来源的播放，并从内存移除索引和会话。切换账户请先断开。已保存的歌单、收藏与历史保留在本机。'))
    }
    body.append(text('h3','官方访问 · 未接入播放'),
      text('p','听岚尚未获得以下平台的桌面接入授权，不能登录、聚合搜索或播放。链接在系统浏览器打开。'))
    for (const [id,label] of [['qq','QQ 音乐'],['kugou','酷狗音乐'],['netease','网易云音乐']])
      action(label+' · 官网 ↗',()=>call('official',id))
    body.append(text('p','网易云音乐个人开发者可按官方说明自行配置 ncm-cli。听岚不会代办注册、配置令牌或调用该工具。'))
    action('官方个人工具说明 ↗',()=>call('official','ncm-help'))
  })
  if (result) await result()
}
async function importPlaylist() {
  const plan=await call('m3u')
  if (!plan) return
  await refresh()
  const items=plan.ids.map(id=>byId.get(id)).filter(Boolean)
  if (!items.length) return notice('没有匹配的本地歌曲。请先导入歌曲，再选择同一位置的 M3U 歌单。')
  await create(items,plan.name,'只匹配已导入的本地歌曲，已去重，跳过 '+plan.skipped+' 项。')
}
async function menu() {
  await choose('听岚音乐',[
    ['全部音乐',()=>navigate('allSources'),'album'],['本地音乐',()=>navigate('library'),'library'],
    ['我的收藏',()=>navigate('favorites'),'heart'],['音乐来源',manageSources,'sources'],['最近播放',()=>navigate('recent'),'clock'],
    ['播放队列',()=>navigate('queue'),'list'],['播放设置',settings,'settings'],['新建歌单',()=>create([]),'plus'],
    ...state.playlists.map(p=>[p.name,()=>navigate(p.id),'album'])
  ])
}
async function navigate(next) {
  const songs = next==='folder'?await call('folder',{id:folder.id}):names[next] ? [] : await call('playlist',{id:next})
  $('filter').value='all'
  $('search').value=''
  view=next
  members=songs
  navigation()
  render()
  $('content').focus({preventScroll:true})
}
async function refresh(initial=false) {
  const cycle=++refreshId
  const snapshot=await call('snapshot')
  if (cycle!==refreshId) return
  state=snapshot
  byId = new Map([...state.library,...state.online].map(t=>[t.id,t]))
  $('sources').textContent='音乐来源'+(state.sources.phase==='disconnected'?'':' · '+phaseNames[state.sources.phase])
  if (initial) {
    prefs=state.prefs
    queue=state.queue.map(reference).filter(Boolean)
    current=reference(state.currentId) || queue[0]
    if (current && state.position?.id === current.id) pendingSeek=state.position.t
    appearance()
    now()
  } else {
    queue=queue.map(t=>reference(t.id)).filter(Boolean)
    if (remote(current) && (!byId.has(current.id) || !state.sources.playback)) stop()
    else current=byId.get(current?.id)
    if (view==='folder') members=await call('folder',{id:folder.id})
    if (!names[view]) {
      if (!state.playlists.some(p=>p.id===view)) view='library'
      else members=await call('playlist',{id:view})
    }
  }
  navigation()
  render()
}
function render() {
  $('first')?.remove()
  const query = $('search').value.trim()
  const target = state.playlists.find(p=>p.id===view)
  const combined=!!query || view==='allSources'
  $('filters').hidden=!combined
  const scope=$('filter').value
  const catalog=scope==='local'?state.library:scope==='jellyfin'?state.online:state.library.concat(state.online)
  visible = combined ? search(catalog,query,state.recent) :
    view==='library' ? state.library : view==='queue' ? queue :
      (view==='recent'?state.recent:view==='favorites'?state.favorites:members).map(reference).filter(Boolean)
  const count = visible.length
  const info = intent(query)
  $('heading').textContent = query ? '搜索结果' : view==='folder'?folder.name:names[view] || target?.name
  $('hero').classList.toggle('art',!query && view==='library')
  const artists = new Set(visible.map(t=>t.artist).filter(a=>a!=='未知歌手')).size
  $('summary').textContent = query ? '匹配 '+count+' 首 · '+(info.recent?'最近播放 ':'')+(info.query||'全部') :
    count ? count+' 首歌曲'+(artists?'  ·  '+artists+' 位歌手':'') : view==='library'?'从文件或文件夹添加本地音频':'暂无歌曲'
  if (combined && scope!=='local' && (scope==='jellyfin' || state.sources.phase!=='disconnected')) {
    $('summary').textContent+=' · Jellyfin '+phaseNames[state.sources.phase]+(state.sources.limited?'（部分索引）':'')
  }
  $('all').hidden = !count
  $('organize').hidden = !count || (target && !query)
  $('options').hidden = !!query
  $('suggest').hidden = !query && !finding
  $('tracks').replaceChildren()
  $('content').scrollTop=0
  page=0
  if (!count) {
    $('tracks').append(text('p',combined?(scope==='jellyfin'&&!state.online.length?'请在音乐来源中连接或刷新个人曲库。':'未找到歌曲，请检查来源或调整搜索词。'):
      view==='library'?'仅在本机建立索引。支持 MP3、FLAC、WAV、OGG 等格式。':'从本地音乐中选择歌曲，再用更多菜单添加。','empty'))
    if (!query && view==='library') {
      const pick=button('选择音乐文件',()=>pickFiles('files'),'plus')
      pick.className='primary'
      $('hero').querySelector('.tools').prepend(pick)
      pick.id='first'
    }
  } else {
    const row=text('div','','row label')
    for (const [label,cls] of [['#',''],['歌曲 / 歌手','cell'],['专辑','cell album'],['时长','cell duration'],['','cell']]) row.append(text(cls?'span':'b',label,cls))
    $('tracks').append(row)
  }
  fill()
}
function fill() {
  for (const [index,t] of visible.slice(page,page+80).entries()) {
    const row=text('div','','row track')
    row.dataset.id=t.id
    row.dataset.number=page+index+1
    const name=button('',()=>start(t,visible))
    name.className='name'
    name.title=[t.title,t.artist,t.album,t.format.toUpperCase()].filter(Boolean).join(' · ')
    const label=(state.favorites.includes(t.id)?'♥ ':'')+t.title
    const artist=(remote(t)||state.online.length?songSource(t)+' · ':'')+t.artist
    name.append(text('strong',label),text('span',artist))
    row.dataset.source=remote(t)?'jellyfin':'local'
    if (remote(t) && (!state.sources.playback || t.locked)) name.title+=' · 需连接并授予播放权限'
    const more=button('',()=>trackOptions(t))
    icon(more,'more','更多操作 · '+t.title)
    row.append(text('b',row.dataset.number),name,text('span',t.album||'—','cell album'),text('span',t.duration?time(t.duration):'—','cell duration'),more)
    $('tracks').append(row)
  }
  page+=80
  $('more').hidden=page>=visible.length
  highlight()
}
function highlight() {
  for (const el of document.querySelectorAll('.track')) {
    const active = el.dataset.id === current?.id
    el.classList.toggle('playing',active)
    el.firstChild.replaceChildren(active ? symbol('bars') : el.dataset.number)
    if (active && current.duration) el.querySelector('.duration').textContent=time(current.duration)
  }
}
async function create(items, suggested='',note='') {
  if (items.some(t=>t.locked)) return notice('包含未连接的来源。请先连接原曲库或移除对应条目。')
  const chosen = capQueue(items)
  const token = await call('stagePlaylist',chosen.map(t=>t.id))
  const name = await modal(chosen.length?'预览新歌单':'新建歌单',{ok:'创建歌单'},body=>{
    const input=text('input','')
    input.placeholder='歌单名称'
    input.setAttribute('aria-label','歌单名称')
    input.value=suggested.slice(0,40)
    input.maxLength=40
    input.required=true
    body.append(input)
    if (chosen.length) {
      if (note) body.append(text('p',note))
      body.append(text('p','将加入 '+chosen.length+' 首歌曲'+(items.length>QUEUE_LIMIT?'（已达歌单上限）':'')))
      const list=text('ol','')
      for (const song of chosen) list.append(text('li',song.title+' · '+song.artist+' · '+songSource(song)))
      body.append(list)
    }
    return input
  })
  const id=await call('confirmPlaylist',{token,confirmed:!!name,name})
  if (!id) return
  await refresh()
  await navigate(id)
  notice('歌单已创建，可从更多菜单撤销')
}
async function undo() {
  if (!state.undo) return
  if (await ask('撤销新建歌单','将移除歌单「'+state.undo.name+'」，保留全部音频文件。','撤销')) {
    await call('undo',{id:state.undo.id})
    await refresh()
  }
}
async function options() {
  const choices=[]
  if (!names[view]) {
    const id=view
    choices.push(['重命名',async()=>{
      const name=await modal('重命名歌单',{ok:'保存'},body=>{
        const input=text('input','')
        input.value=$('heading').textContent
        input.maxLength=40
        input.required=true
        input.setAttribute('aria-label','新名称')
        body.append(input)
        return input
      })
      if (name) {await call('rename',{id,name});await refresh()}
    }],['删除歌单',async()=>{
      if (await ask('删除歌单','只删除当前歌单，全部音频文件都会保留。','删除')) {await call('delete',{id});await refresh()}
    }])
  }
  if (view==='folder') choices.push(['移除此文件夹的索引',async()=>{
    if (await call('forgetFolder',folder.id)) {
      if (current && members.includes(current.id)) stop()
      view='library'
      await refresh()
      notice('已移除索引，原文件保留')
    }
  }])
  if (view==='recent') choices.push(['清空播放记录',async()=>{
    if (await ask('清空记录','会删除本地播放历史，无法撤销。','清空')) {await call('clearRecent');await refresh()}
  }])
  if (view==='queue') choices.push(['清空播放队列',async()=>{
    if (await ask('清空播放队列','播放将停止，曲库不受影响。','清空')) {stop();queue=[];await saveQueue();render()}
  }])
  if (state.undo) choices.push(['撤销新建「'+state.undo.name+'」',undo])
  choices.push(['音乐来源',manageSources,'sources'],['新建空歌单',()=>create([]),'plus'],['播放设置',settings,'settings'])
  await choose('更多操作',choices)
}
async function trackOptions(t) {
  const selected = view
  const choices=[
    ['下一首播放',async()=>{
      queue=playNextTracks(queue,current?.id,[t])
      await updateQueue(t)
    },'next'],
    ['加入播放队列',async()=>{
      queue=appendTracks(queue,[t])
      await updateQueue(t)
    },'list'],
    ['添加到歌单',()=>choose('添加到歌单',[
      ['新建歌单',()=>create([t]),'plus'],
      ...state.playlists.map(p=>[p.name,async()=>{
        const n=await call('add',{id:p.id,ids:[t.id]})
        await refresh()
        notice(n?'已添加到歌单':'曲目已存在或歌单已满')
      },'album'])
    ]),'plus']
  ]
  if (t.locked) choices.splice(0,choices.length,['连接原曲库',manageSources,'sources'])
  const liked=state.favorites.includes(t.id)
  if (!t.locked || liked) choices.unshift([liked?'取消收藏':'加入收藏',async()=>{
    await call('favorite',{id:t.id,add:!liked})
    await refresh()
    notice(liked?'已取消收藏':'已加入我的收藏')
  },'heart'])
  if (!$('search').value && !names[selected]) choices.push(['从歌单移除',async()=>{await call('remove',{id:selected,ids:[t.id]});await refresh()}])
  if (!$('search').value && selected==='queue') {
    const i=queue.findIndex(row=>row.id===t.id)
    for (const [label,to] of [['向上移动',i-1],['向下移动',i+1]]) {
      if (to>=0 && to<queue.length) choices.push([label,async()=>{queue=moveTrack(queue,t.id,to);await saveQueue();render()}])
    }
    choices.push(['从队列移除',async()=>{
      if (current?.id===t.id) stop()
      queue=queue.filter(row=>row.id!==t.id)
      await saveQueue()
      render()
    }])
  }
  if (!remote(t)) choices.push(['从曲库移除',async()=>{
    if (await ask('移除「'+t.title+'」','将从歌单、队列和播放记录移除此曲目，不删除原始文件。','移除')) {
      if (current?.id===t.id) stop()
      await call('forget',{id:t.id})
      await refresh()
    }
  }])
  await choose(t.title,choices,[songSource(t),t.artist,t.album,t.format.toUpperCase()].filter(Boolean).join(' · '))
}
function saveQueue() {
  return call('queue',{ids:queue.map(t=>t.id),id:current?.id})
}
async function updateQueue(t) {
  await saveQueue()
  if (view==='queue') render()
  notice(queue.some(row=>row.id===t.id)?'播放队列已更新':'队列已满，最多 '+QUEUE_LIMIT+' 首')
}
function now() {
  $('title').textContent=current?.title || '尚未播放'
  $('artist').textContent=current?.artist || '听岚音乐'
  document.title=current ? current.title+' · 听岚音乐':'听岚音乐'
  if (media) media.metadata=current ? new MediaMetadata({title:current.title,artist:current.artist,album:current.album || ''}) : null
  $('elapsed').textContent=time(pendingSeek||0)
  $('total').textContent=time(current?.duration||0)
  $('seek').value=pendingSeek||0
  $('seek').disabled=true
  highlight()
}
function stop() {
  audio.pause()
  audio.removeAttribute('src')
  audio.load()
  icon($('play'),'play','播放')
  current=undefined
  started=undefined
  pendingSeek=undefined
  now()
}
async function play() {
  try {await audio.play()}
  catch (e) { if (e.name!=='AbortError') unavailable() }
}
function unavailable() {
  icon($('play'),'play','重新播放')
  if (remote(current)) return notice('无法播放此来源。请检查网络、原曲库权限或格式，恢复后可重试。')
  notice('无法播放。请检查文件是否移动、被替换或格式不受支持，尝试重新导入。')
}
async function start(t,items=queue,resume=false) {
  if (!t) return
  if (remote(t) && (!state.sources.playback || !byId.has(t.id) || t.locked)) {
    if (audio.ended) icon($('play'),'play','播放')
    notice('需在音乐来源中连接原曲库并允许播放。不会自动切换来源。')
    return
  }
  const i=items.findIndex(item=>item.id===t.id)
  queue=capQueue(i>=QUEUE_LIMIT?items.slice(i):items)
  if (items.length>QUEUE_LIMIT) notice('单次播放队列上限为 '+QUEUE_LIMIT+' 首')
  audio.pause()
  started=undefined
  if (!resume) pendingSeek=undefined
  current=t
  lastPosition=0
  audio.src='mingmusic://local/'+(remote(t)?'source/'+t.id:'audio/'+t.localId)+'?attempt='+(++attempt)
  now()
  const saving=saveQueue()
  await Promise.all([saving,play()])
}
function toggle() {
  if (current && (!audio.getAttribute('src') || audio.error)) return start(current,queue,true)
  if (!audio.paused) { audio.pause(); return }
  if (current) return play()
  const items=queue.length?queue:visible
  return items.length?start(items[0],items):pickFiles('files')
}
function step(delta,ended=false) {
  if (!queue.length) return
  const i=queue.findIndex(t=>t.id===current?.id)
  if (ended && prefs.mode==='order' && i===queue.length-1) {audio.currentTime=0;return}
  const next = prefs.mode==='shuffle' && queue.length>1 && i>=0 ? randomOtherIndex(i,queue.length) :
    ended && prefs.mode==='one'?i:(i+delta+queue.length)%queue.length
  return start(queue[next])
}
function position() {
  if (!current || !audio.getAttribute('src') || !Number.isFinite(audio.duration) || started!==current.id) return
  lastPosition=audio.currentTime
  call('position',{id:current.id,t:audio.ended?0:lastPosition})
}
function adjustVolume(value) {
  value=Math.min(1,Math.max(0,value))
  if (value>0) previousVolume=value
  prefs.volume=value
  appearance()
  clearTimeout(volumeTimer)
  volumeTimer=setTimeout(()=>call('prefs',{volume:value}),150)
}
audio.onloadedmetadata=()=>{
  if (!current || !Number.isFinite(audio.duration)) return
  current.duration=audio.duration
  $('seek').disabled=false
  $('seek').max=audio.duration
  $('total').textContent=time(audio.duration)
  if (pendingSeek && pendingSeek<audio.duration-.3) audio.currentTime=pendingSeek
  pendingSeek=undefined
  highlight()
}
audio.ontimeupdate=()=>{
  $('elapsed').textContent=time(audio.currentTime)
  $('seek').value=audio.currentTime
  if (Math.abs(audio.currentTime-lastPosition)>=4) position()
}
audio.onplaying=async()=>{
  if (!current || audio.paused) return
  icon($('play'),'pause','暂停')
  if (current && started!==current.id) {
    started=current.id
    state.recent=await call('played',{id:current.id,duration:audio.duration})
  }
}
audio.onpause=()=>{icon($('play'),'play','播放');position()}
audio.onended=()=>step(1,true)
audio.onerror=unavailable
async function imported(result,autoplay=false) {
  if (!result) return
  await refresh()
  if (current && result.ids.includes(current.id)) {
    audio.pause()
    audio.removeAttribute('src')
    audio.load()
    started=undefined
    now()
  }
  await navigate('library')
  const items=result.ids.map(id=>byId.get(id)).filter(Boolean)
  notice('已索引 '+items.length+' 首'+(result.skipped?'，跳过 '+result.skipped+' 个无法读取的项目':'')+(result.limited?'，已达扫描上限':''))
  if (autoplay && items.length) await start(items[0],items)
}
async function pickFiles(kind) {
  await imported(await call('pick',kind))
}
let finding = false
async function suggest() {
  if (finding) { await call('cancelAI'); return }
  const input = $('search'), query = input.value.trim()
  if (!query) return
  finding = true
  $('suggest').textContent = '取消 AI'
  try {
    const plan = await call('suggest',query)
    if (!plan || input.value.trim() !== query) return
    if (await ask('核对 AI 建议','只在本机搜索「'+plan.query+'」'+(plan.action==='playlist'?'，并预览匹配的歌单。':'。'),'在本机查找')) {
      await preview(plan)
    }
  } finally {
    finding = false
    $('suggest').textContent = 'AI 找歌'
    $('suggest').hidden = !input.value.trim()
  }
}
async function preview(plan) {
  if ($('dialog').open) {pendingPreview=plan;return}
  $('filter').value='local'
  $('search').value=plan.query
  navigation()
  render()
  if (!visible.length) {notice('没有匹配的本地曲目');return}
  if (plan.action==='playlist') await create(visible,plan.name || intent(plan.query).query)
}
function scale(delta) {
  const next=Math.min(200,Math.max(100,delta?prefs.scale+delta:100))
  preference({scale:next})
  notice('文字大小 '+next+'%')
}
function keyboard(e) {
  if (e.isComposing || $('dialog').open || e.altKey) return
  const key=e.key.toLowerCase()
  const ctrl=e.ctrlKey || e.metaKey
  const handlers={
    'k':()=>{$('search').focus();$('search').select()},
    'f':()=>{$('search').focus();$('search').select()},
    'o':()=>pickFiles('files'), 'n':()=>create([]), ',':settings,
    'arrowleft':()=>step(-1), 'arrowright':()=>step(1),
    'arrowup':()=>adjustVolume(prefs.volume+.05),'arrowdown':()=>adjustVolume(prefs.volume-.05),
    '+':()=>scale(25), '=':()=>scale(25), '-':()=>scale(-25), '0':()=>scale(0)
  }
  if (ctrl && Object.hasOwn(handlers,key)) {e.preventDefault();handlers[key]();return}
  if (ctrl || e.target.closest('input,button,select,textarea')) return
  if (key===' ') {e.preventDefault();toggle()}
  if ((key==='arrowright'||key==='arrowleft') && Number.isFinite(audio.duration)) {
    e.preventDefault()
    audio.currentTime=Math.max(0,Math.min(audio.duration,audio.currentTime+(key==='arrowleft'?-5:5)))
  }
}
async function init() {
  for (const el of document.querySelectorAll('[data-icon]')) icon(el,el.dataset.icon,el.getAttribute('aria-label'))
  for (const el of document.querySelectorAll('[data-view]')) el.onclick=()=>navigate(el.dataset.view)
  await refresh(true)
  $('import').onclick=()=>choose('导入本地音乐',[
    ['选择音频文件',()=>pickFiles('files'),'album'],
    ['选择音乐文件夹',()=>pickFiles('folder'),'library'],
    ['导入本地 M3U 歌单',importPlaylist,'list'],
    ['从 CoCo Music 导入',migrate,'list']
  ],'只索引你选择的音频，保留原文件。移动或替换文件后，请重新导入。')
  $('cancel').onclick=()=>call('cancel')
  $('menu').onclick=menu
  $('sources').onclick=$('manage').onclick=manageSources
  $('filter').onchange=render
  $('settings').onclick=settings
  $('create').onclick=()=>create([])
  $('organize').onclick=()=>create(visible,intent($('search').value).query)
  $('all').onclick=()=>start(visible[0],visible)
  $('options').onclick=options
  $('suggest').onclick=suggest
  $('more').onclick=fill
  $('search').oninput=()=>{navigation();render()}
  $('search').onkeydown=e=>{
    if (e.key==='Enter' && !e.isComposing && visible.length) {
      const plan=intent(e.target.value)
      if (plan.playlist) create(visible,plan.query)
      else $('tracks').querySelector('.name')?.focus()
    }
  }
  $('mode').onclick=()=>{
    const mode=playModes[(playModes.indexOf(prefs.mode)+1)%playModes.length]
    preference({mode})
    notice(playModeLabels[mode])
  }
  $('play').onclick=toggle
  $('prev').onclick=()=>step(-1)
  $('next').onclick=()=>step(1)
  $('queue').onclick=()=>navigate('queue')
  $('volume').oninput=()=>adjustVolume($('volume').value/100)
  $('mute').onclick=()=>adjustVolume(prefs.volume?0:previousVolume)
  $('seek').oninput=()=>{audio.currentTime=Number($('seek').value)}
  window.addEventListener('keydown',keyboard)
  window.addEventListener('resize',layout)
  systemDark.addEventListener('change',appearance)
  if (media) {
    media.setActionHandler('play',()=>{if(audio.paused) toggle()})
    media.setActionHandler('pause',()=>audio.pause())
    media.setActionHandler('previoustrack',()=>step(-1))
    media.setActionHandler('nexttrack',()=>step(1))
  }
  window.music.listen(({topic,value})=>{
    if (topic==='sources') {
      if (!value.playback && remote(current)) stop()
      if (value.reason) notice(value.reason)
      if (value.phase==='loading') notice('正在读取个人曲库，可在音乐来源中断开')
      if (value.phase==='connected') notice('Jellyfin · '+value.count+' 首'+(value.playback?' · 已允许播放':' · 仅读取曲目'))
      refresh()
    }
    if (topic==='open') imported(value,true)
    if (topic==='preview') preview(value)
    if (topic==='notice') notice(value)
    if (topic==='progress') {$('progress').hidden=!value;$('count').textContent=value}
  })
  const config=await call('ready')
  lowMemory=config.lowMemory
  version=config.version
  appearance()
  root.dataset.ready='true'
}
init()
