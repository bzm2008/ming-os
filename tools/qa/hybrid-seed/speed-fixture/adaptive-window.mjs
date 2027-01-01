// Browser-only, local per-wire RTT observation. No addresses/SDP/logging,
// network calls, signaling, additional resource limits or security changes.
export function mingRtcConnected(pc) {
  return !!pc && pc.connectionState==='connected' &&
    (pc.iceConnectionState==='connected'||pc.iceConnectionState==='completed')
}
export function mingRtcReset(state) {
  state.active=false;state.good=0;state.validAt=-Infinity;state.rttMs=null
}
export function mingRtcObserve(wire,pc,stats,now) {
  const state=wire._mingRtcWindow
  if(!state||state.pc!==pc)return false
  if(wire.destroyed||!mingRtcConnected(pc)){mingRtcReset(state);return false}
  try {
    let selected=null
    for(const item of stats.values()){
      if(item.type==='candidate-pair'&&item.state==='succeeded'&&item.nominated===true){
        if(selected){mingRtcReset(state);return false}
        selected=item
      }
    }
    // Native browser stats use seconds; never apply this to Node polyfill.
    const rttMs=selected?.currentRoundTripTime*1000
    if(!selected||stats.get(selected.localCandidateId)?.protocol!=='udp'||
       !Number.isFinite(rttMs)||rttMs<=0||rttMs>10000||
       !Number.isFinite(now)){mingRtcReset(state);return false}
    state.rttMs=rttMs;state.validAt=now
    if(rttMs<=30)state.good=Math.min(3,state.good+1)
    else if(rttMs>=35||!state.active){state.good=0;state.active=false}
    // Hysteresis only while already low; new activation needs 3 <=30ms.
    if(state.good===3)state.active=true
    return state.active
  }catch{mingRtcReset(state);return false}
}
export function mingRtcFloor(wire,now=performance.now()) {
  const state=wire?._mingRtcWindow
  if(!state||wire.type!=='webrtc'||wire.destroyed)return false
  if(!mingRtcConnected(state.pc)||!Number.isFinite(now)||
     now-state.validAt>2500||now<state.validAt){
    // Inactive and no observed stats yet should not reset a partial valid
    // streak unless its previous real observation is genuinely stale.
    mingRtcReset(state);return false
  }
  return state.active===true
}
export function mingRtcProbe(wire,peers,now=performance.now()) {
  if(!wire||wire.type!=='webrtc'||wire.destroyed)return
  let state=wire._mingRtcWindow
  if(!state){
    let pc=null
    try {
      for(const peer of peers?.values()||[]){
        if(peer.wire===wire){pc=peer.conn?._pc;break}
      }
    }catch{}
    // Pinned WebTorrent/simple-peer association only, no probing network.
    if(!pc||typeof pc.getStats!=='function')return
    state=wire._mingRtcWindow={pc,active:false,good:0,validAt:-Infinity,rttMs:null,
      lastAttempt:-Infinity,pending:false,attempts:0}
  }
  const pc=state.pc
  if(!mingRtcConnected(pc)){mingRtcReset(state);return}
  if(!Number.isFinite(now)||state.pending||
     now-state.lastAttempt<(state.attempts<3?250:1000))return
  state.pending=true;state.lastAttempt=now;state.attempts++
  try {
    Promise.resolve(pc.getStats()).then(stats=>{
      mingRtcObserve(wire,pc,stats,performance.now())
    },()=>mingRtcReset(state)).finally(()=>{state.pending=false})
  }catch{state.pending=false;mingRtcReset(state)}
}
