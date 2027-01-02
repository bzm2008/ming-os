// Deterministic local search. Never interprets metadata as an instruction.
export function intent(text) {
  const original = text.normalize('NFKC').trim().toLocaleLowerCase()
  const recent = /^(?:最近播放|最近听过|最近听的)/.test(original)
  const playlist = /(?:整理|生成|创建|做|建).{0,8}歌单|加入歌单/.test(original)
  const query = original
    .replace(/^(?:帮我|请|我想|我要|给我|为我|想要|想|把|找一下|找找|找出|找|搜索|听听|听|播放|来点|来首|来些|本地|曲库里|收藏的|最近听过|最近播放|最近听的|歌手|专辑|歌曲|\s)+/u,'')
    .replace(/(?:整理|生成|创建|做|建|加入).{0,8}歌单.*$/u,'')
    .replace(/(?:的歌(?:曲)?|的音乐|唱的歌|所有歌|的作品|的曲目|的歌曲列表|吧|[。！？])$/u,'')
    .replace(/[《》“”「」]/gu,'').trim()
  return {original,query,recent,playlist}
}
export function search(items, text, recentIds=[]) {
  const {original,query,recent} = intent(text)
  if (!original) return items
  const tokens = (query || (recent?'':original)).split(/\s+/)
  const rank = new Map(recentIds.map((id,i)=>[id,i]))
  const result = items.filter(t=>{
    const value = [t.title,t.artist,t.album,t.format].join(' ').normalize('NFKC').toLocaleLowerCase()
    return (!recent || rank.has(t.id)) && (value.includes(original) || tokens.every(token=>value.includes(token)))
  })
  return recent ? result.sort((a,b)=>rank.get(a.id)-rank.get(b.id)) : result
}
