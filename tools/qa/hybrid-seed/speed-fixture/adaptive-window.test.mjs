import assert from 'node:assert/strict'
import test from 'node:test'
import {mingRtcObserve,mingRtcFloor,mingRtcProbe} from './adaptive-window.mjs'
const stats=(ms,proto='udp')=>new Map([['l',{type:'local-candidate',protocol:proto}],['p',{type:'candidate-pair',state:'succeeded',nominated:true,localCandidateId:'l',currentRoundTripTime:ms/1000}]])
function setup(){
 const pc={connectionState:'connected',iceConnectionState:'completed',getStats:()=>Promise.resolve(stats(20))}
 const wire={type:'webrtc',destroyed:false}
 const peers=new Map([['fixed',{wire,conn:{_pc:pc}}]])
 return {wire,pc,peers}
}
test('three local low UDP RTT observations only, hysteresis, high/unknown/disconnected fail closed',async()=>{
 const {wire,pc,peers}=setup()
 mingRtcProbe(wire,peers,0)
 await Promise.resolve();await Promise.resolve()
 const t=performance.now()
 assert.equal(mingRtcFloor(wire,t),false)
 assert.equal(mingRtcObserve(wire,pc,stats(21),t+250),false)
 assert.equal(mingRtcObserve(wire,pc,stats(20),t+500),true)
 assert.equal(mingRtcFloor(wire,t+501),true)
 assert.equal(mingRtcObserve(wire,pc,stats(32),t+1000),true)
 assert.equal(mingRtcObserve(wire,pc,stats(35),t+1500),false)
 assert.equal(mingRtcFloor(wire,t+1501),false)
 for(let i=0;i<3;i++)assert.equal(mingRtcObserve(wire,pc,stats(20),t+2000+250*i),i===2)
 assert.equal(mingRtcFloor(wire,t+5100),false) // stale
 for(let i=0;i<3;i++)mingRtcObserve(wire,pc,stats(22),t+5200+250*i)
 assert.equal(mingRtcFloor(wire,t+5701),true)
 pc.connectionState='disconnected'
 assert.equal(mingRtcFloor(wire,t+5702),false)
 pc.connectionState='connected'
 assert.equal(mingRtcObserve(wire,pc,stats(20),t+5800),false)
 assert.equal(mingRtcObserve(wire,pc,stats(20,'tcp'),t+6050),false)
 assert.equal(mingRtcObserve(wire,pc,new Map(),t+6300),false)
 const ambiguous=stats(20);ambiguous.set('p2',{...ambiguous.get('p')})
 assert.equal(mingRtcObserve(wire,pc,ambiguous,t+6550),false)
 assert.equal(mingRtcObserve(wire,pc,stats(0),t+6800),false)
 assert.equal(mingRtcObserve(wire,pc,stats(50),t+7050),false)
 assert.equal(mingRtcObserve(wire,pc,stats(100),t+7300),false)
 for(let i=0;i<3;i++)mingRtcObserve(wire,pc,stats(20),t+7500+250*i)
 wire.destroyed=true
 assert.equal(mingRtcFloor(wire,t+8001),false)
})
test('missing/non-RTC/other peers never enabled, probe rate bounded',async()=>{
 const {wire,pc,peers}=setup();let calls=0
 pc.getStats=()=>{calls++;return Promise.resolve(stats(20))}
 mingRtcProbe({type:'tcpIncoming'},peers,0)
 mingRtcProbe({type:'webrtc'},new Map(),0)
 for(let i=0;i<10;i++)mingRtcProbe(wire,peers,i)
 await Promise.resolve();await Promise.resolve()
 assert.equal(calls,1);assert.equal(mingRtcFloor(wire),false)
 mingRtcProbe(wire,peers,10);assert.equal(calls,1)
})
