// Read only the top document's dominant visible player. Never return page text,
// addresses, images or sound. The caller keeps element references in memory only.
const [local, requestPlay] = arguments;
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
// Classify a missing player without copying any page text, URL, response
// body, network address, credential, images or audio into the test report.
if (!local && !requestPlay && (!v || area(v) < 320 * 180)) {
  const nav = performance.getEntriesByType("navigation")[0];
  const resources = performance.getEntriesByType("resource");
  Object.assign(result, {
    document_complete: document.readyState === "complete",
    http_status: Number(nav?.responseStatus || 0),
    declared_scripts: document.scripts.length,
    loaded_scripts: resources.filter(e => e.initiatorType === "script" && e.duration > 0).length,
    large_iframes: [...document.querySelectorAll("iframe")].filter(el => area(el) >= 320 * 180).length,
    video_elements: document.querySelectorAll("video").length,
    visible_video_area: v ? Math.round(area(v)) : 0
  });
}
// Only classify explicit, visible notices. A paused player or a footer copyright
// statement alone says nothing about territorial or programme rights.
function visibleNotice() {
  const box = v && area(v) >= 320 * 180 ? v.getBoundingClientRect() : null;
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  const fragments = [];
  for (let node; (node = walker.nextNode());) {
    if (!node.nodeValue.trim() || !node.parentElement ||
        node.parentElement.closest("script,style,footer,nav,template,noscript")) continue;
    const range = document.createRange();
    range.selectNodeContents(node);
    const r = range.getBoundingClientRect();
    if (!r.width || !r.height || r.bottom < 0 || r.top > innerHeight ||
        r.right < 0 || r.left > innerWidth || !area(node.parentElement)) continue;
    if (box && (r.bottom < box.top || r.top > box.bottom || r.right < box.left || r.left > box.right)) continue;
    fragments.push(node.nodeValue.trim());
  }
  const text = fragments.join("").replace(/\s+/g, " ");
  const rules = [
    ["region", /(?:所在|当前|本|该|此|您所处的?).{0,5}(?:地区|区域|国家|地域).{0,12}(?:不能|不可|无法|不支持|不提供|暂未|不允许|受限|限制)|仅限.{0,8}(?:境内|大陆|地区)|(?:境外|海外).{0,8}(?:无法|不可|不支持|不能)|not available in (?:your|this) (?:region|country)/i],
    ["rights", /(?:版权|转播权|播出权).{0,14}(?:限制|原因|问题|保护|无法|暂停|不提供|不能)|(?:没有|未获得|无权).{0,6}(?:版权|转播权|播出权)|copyright restrictions/i],
    ["authorization", /(?:请先|需要|请).{0,4}(?:登录|登陆|验证).{0,8}(?:播放|观看|继续)|(?:登录|登陆|验证)后.{0,5}(?:观看|播放)|仅限会员|请完成.{0,6}验证/],
    ["browser", /浏览器.{0,12}(?:不支持|版本过低|无法播放|不兼容)|(?:不支持|请更换|请升级).{0,6}浏览器|browser (?:is )?not supported/i],
    ["unavailable", /(?:直播|视频|节目|频道).{0,5}(?:暂时无法播放|暂不提供|暂不可用|暂时无法观看|暂未开始|暂不支持|已结束)|播放失败|加载失败，请重试|视频源不可用/],
    ["prompt", /点击.{0,4}(?:播放|开始播放|继续播放|播放直播|开启播放|播放视频|观看直播)|click to play/i]
  ];
  return rules.find(([, pattern]) => pattern.test(text))?.[0] || "none";
}
if (!local && (!v || v.paused || v.error || v.readyState < 3)) {
  result.notice = visibleNotice();
  if (!["none", "prompt"].includes(result.notice)) return {state: "notice", notice: result.notice};
}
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
if (local) return result;
result.source = ["empty", "attached", "loading", "no_source"][v.networkState];
result.ready = v.readyState;
result.activated = Boolean(navigator.userActivation?.hasBeenActive);
result.controls = v.controls;
if ((v.paused || result.muted) && !v.error && !v.ended) {
  const box = v.getBoundingClientRect();
  const center = document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2);
  result.center = center === v ? "video" : "overlay";
  // Match icon-only play controls as well as exact accessible labels. Never
  // interact with navigation links, forms, advertisements or unrelated UI.
  for (const el of document.querySelectorAll(
         'button,[role="button"],[title],[aria-label],[class*="play" i],[id*="play" i],[class*="mute" i]')) {
    if (!area(el) || el.closest('a[href]:not([href="#"]),form,[aria-disabled="true"],[role="dialog"]') ||
        el.disabled || el === v || el.contains(v)) continue;
    const r = el.getBoundingClientRect();
    const x = r.x + r.width / 2, y = r.y + r.height / 2;
    if (x < box.x || x > box.right || y < box.y || y > box.bottom + 36 ||
        !el.contains(document.elementFromPoint(x, y))) continue;
    const labels = [el.getAttribute("aria-label"), el.getAttribute("title"), el.innerText]
      .filter(Boolean).map(t => t.trim().replace(/\s+/g, " "));
    const names = [el.id, ...el.classList];
    const icon = names.some(n => /^(?:(?:vjs|video|player|live|big|icon|btn)[-_]?){0,3}play(?:[-_]?(?:btn|button|icon|control|big|start))?$/i.test(n));
    const label = labels.some(t => /^(?:点击|单击|立即|开始|继续|确认|点击开始)?(?:播放|观看)(?:直播|视频|本节目)?(?:[（(]空格[）)])?$|^(?:click to )?play(?: video)?$/i.test(t));
    if (v.paused && (label || (icon && !labels.some(t => /暂停|重播|回放|广告|pause|replay/i.test(t))))) {
      result.play = el;
      result.trigger = label ? "label" : "icon";
    }
    if (result.muted && labels.some(t => /^(取消静音|开启声音|打开声音|点击开启声音|unmute)$/i.test(t)))
      result.unmute = el;
  }
  if (v.paused && !result.play && center === v && !v.closest("a,form")) {
    result.play = v;
    result.trigger = "video";
  }
}
if (requestPlay) {
  // This is the page's existing player. Do not attach a source, change its
  // volume, override the site's controls, or fabricate an activation event.
  if ([...document.querySelectorAll('dialog[open],[aria-modal="true"]')].some(area))
    return {attempt: "not_ready"};
  if (requestPlay !== v || !v.paused || v.error || v.ended || v.readyState < 1 ||
      !["attached", "loading"].includes(result.source)) return {attempt: "not_ready"};
  const refused = e => ({attempt: ["NotAllowedError", "NotSupportedError", "AbortError",
    "SecurityError", "InvalidStateError"].includes(e.name) ? e.name : "rejected"});
  return Promise.race([
    Promise.resolve().then(() => v.play()).then(() => ({attempt: "resolved"}), refused),
    new Promise(resolve => setTimeout(() => resolve({attempt: "pending"}), 2500))
  ]);
}
return result;
