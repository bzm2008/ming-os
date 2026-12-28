// Optional offline DOM contract tests. Never contact or open a real player.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "sample.js"), "utf8");
const rect = {x:0, y:0, left:0, top:0, right:960, bottom:540, width:960, height:540};
const visible = {
  getBoundingClientRect: () => rect, checkVisibility: () => true,
  closest: () => null, contains(other) { return this === other; }
};
let plays = 0;
const video = {
  ...visible, paused:true, readyState:4, networkState:1, videoWidth:1280, videoHeight:720,
  volume:1, mozHasAudio:true, currentTime:1, controls:false, duration:Infinity, seekable:{length:0},
  getVideoPlaybackQuality: () => ({totalVideoFrames:24, droppedVideoFrames:1}),
  get currentSrc() { throw Error("never inspect media URLs"); },
  get src() { throw Error("never inspect media URLs"); },
  play() { plays++; return Promise.reject({name:"NotAllowedError", message:"private"}); }
};
const icon = {...visible, id:"", classList:["bigPlayBtn"], getAttribute: () => null};
const context = vm.createContext({
  innerWidth:1360, innerHeight:840, video, navigator:{}, NodeFilter:{SHOW_TEXT:4},
  location:{origin:"https://tv.cctv.com", pathname:"/live/cctv13/index.shtml"},
  setTimeout: () => {}
});
function probe(text, control, request=false) {
  context.document = {
    hidden:false, body:{}, elementFromPoint: () => control || video,
    createTreeWalker() {
      let next = {nodeValue:text, parentElement:visible};
      return {nextNode() {const node = next; next = null; return node;}};
    },
    createRange: () => ({...visible, selectNodeContents() {}}),
    querySelectorAll: selector => selector === "video" ? [video] :
      selector.startsWith("dialog") || !control ? [] : [control]
  };
  return vm.runInContext("(function(){" + source + "})(false," + (request ? "video" : "null") + ")", context);
}
(async () => {
  for (const [notice, text] of [
    ["rights","由于版权原因，当前节目无法播放"], ["region","您所在地区暂不支持观看"],
    ["authorization","请先登录再观看"], ["browser","当前浏览器不支持播放"],
    ["unavailable","本频道暂不可用"]
  ]) {
    const response = await probe(text, icon, true);
    assert.deepEqual(Object.keys(response).sort(), ["notice", "state"]);
    assert.equal(response.notice, notice);
  }
  assert.equal(plays, 0);
  assert.equal(probe("版权所有", icon).trigger, "icon");
  assert.equal(probe("点击播放", {...icon, innerText:"点击播放"}).trigger, "label");
  assert.equal(probe("").trigger, "video");
  assert.equal((await probe("", null, true)).attempt, "NotAllowedError");
  assert.equal(plays, 1);
  video.readyState = video.networkState = 0;
  assert.equal((await probe("", null, true)).attempt, "not_ready");
  assert.equal(plays, 1);
  // No direct playback request, no source URL and no plaintext labels on a cover.
  const badge = {...visible, getAttribute: key => key === "aria-label" ? "因版权限制无法播放" : null};
  const frame = {...visible, getAttribute: () => null,
    querySelectorAll: selector => selector.startsWith("img[alt]") ? [badge] : []};
  context.performance = {getEntriesByType: () => []};
  const testCovered = () => {
    const doc = context.document;
    doc.scripts = [];
    doc.readyState = "interactive";
    doc.querySelectorAll = selector => selector === "video" ? [video] : [];
    doc.createTreeWalker = () => ({nextNode: () => null});
    return vm.runInContext("(function(){" + source + "})(false,null)", context);
  };
  video.closest = selector => selector.startsWith("#player") ? frame : null;
  video.getBoundingClientRect = () => ({...rect,width:0,height:0,right:0,bottom:0});
  video.paused = true;
  const restricted = testCovered();
  assert.equal(restricted.state, "notice");
  assert.equal(restricted.notice, "rights");
  assert.equal(restricted.play, undefined);
  badge.getAttribute = key => key === "aria-label" ? "private test label" : null;
  const counter = testCovered();
  assert.equal(counter.state, "missing");
  assert.equal(counter.document_interactive, true);
  assert.equal(counter.covered_player, true);
  assert.equal(counter.play, undefined);
  assert(!JSON.stringify(counter).includes("private test label"));
  assert.equal(plays, 1);
  context.location.origin = "https://example.invalid";
  assert.equal(probe("").state, "wrong_page");
  console.log("sample.js checks passed");
})().catch(e => {console.error(e); process.exitCode = 1;});
