// Read only the top document's dominant visible player. Never return page text,
// addresses, images or sound. The caller keeps element references in memory only.
const local = arguments[0];
if (local ? location.hostname !== "127.0.0.1" :
    location.origin !== "https://tv.cctv.com" ||
    !/^\/live\/cctv13\/(index\.shtml)?$/.test(location.pathname))
  return {state: "wrong_page"};
if (document.hidden) return {state: "background"};

function area(el) {
  const b = el.getBoundingClientRect();
  if (!el.checkVisibility({opacityProperty: true, visibilityProperty: true})) return 0;
  return Math.max(0, Math.min(innerWidth, b.right) - Math.max(0, b.left)) *
         Math.max(0, Math.min(innerHeight, b.bottom) - Math.max(0, b.top));
}

const v = [...document.querySelectorAll("video")].sort((a, b) => area(b) - area(a))[0];
const result = {state: "missing"};
if (local) {
  const button = document.getElementById("start");
  if (button.dataset.failed) return {state: "fixture_error"};
  if (!button.disabled) result.play = button;
  result.toneHits = Number(button.dataset.hits || 0);
  result.firstMs = Number(button.dataset.first ?? -1);
}
if (!v || area(v) < 320 * 180) return result;

const q = v.getVideoPlaybackQuality();
Object.assign(result, {
  element: v,
  state: v.error ? "media_error" : v.ended ? "ended" : v.paused ? "paused" :
         v.readyState < 3 ? "waiting" : "playing",
  error: v.error?.code ?? 0, at: v.currentTime,
  width: v.videoWidth, height: v.videoHeight,
  frames: q.totalVideoFrames, dropped: q.droppedVideoFrames,
  track: v.mozHasAudio === true, muted: v.muted || v.volume === 0,
  infinite: v.duration === Infinity,
  edge: v.seekable.length ? v.seekable.end(v.seekable.length - 1) : 0
});
if (!local && (v.paused || result.muted) && !v.error && !v.ended) {
  // Only explicit playback controls over this player. No arbitrary page clicks.
  const box = v.getBoundingClientRect();
  for (const el of document.querySelectorAll(
         'button,[role="button"],[title],[aria-label],.vjs-big-play-button,.vjs-play-control')) {
    if (!area(el) || el.closest('a,form') || el.disabled) continue;
    const r = el.getBoundingClientRect();
    const x = r.x + r.width / 2, y = r.y + r.height / 2;
    if (x < box.x || x > box.right || y < box.y || y > box.bottom ||
        !el.contains(document.elementFromPoint(x, y))) continue;
    const label = (el.getAttribute("aria-label") || el.title || el.textContent || "").trim();
    if (v.paused && (/^(点击播放|播放|开始播放|播放直播|play|play video)$/i.test(label) ||
                     el.matches(".vjs-big-play-button,.vjs-play-control.vjs-paused")))
      result.play = el;
    if (result.muted && /^(取消静音|开启声音|打开声音|unmute)$/i.test(label))
      result.unmute = el;
  }
  if (v.paused && !result.play && v.controls &&
      document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2) === v)
    result.play = v;
}
return result;
