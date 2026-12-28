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
    document_loading: document.readyState === "loading",
    document_interactive: document.readyState === "interactive",
    external_script_count: document.querySelectorAll("script[src]").length,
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
  // Include visible accessibility notices on the cover. Never retain the
  // attributes, inspect a resource address or look into another document.
  if (!box && v) {
    const shell = v.closest("#player, .player, #video_flash, .video_flash, .video-js, [data-player]");
    if (shell && area(shell) >= 320 * 180) {
      for (const el of [shell, ...shell.querySelectorAll("img[alt], [aria-label], [title]")]) {
        if (area(el) < 100 || el.closest('form, [aria-hidden="true"], [inert]')) continue;
        for (const name of ["aria-label", "title", "alt"]) {
          const label = el.getAttribute(name);
          if (label && label.trim()) fragments.push(" " + label.trim().slice(0, 180) + " ");
        }
      }
    }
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
if (!v || area(v) < 320 * 180) {
  if (local || requestPlay || !v || !v.paused || !["none", "prompt"].includes(result.notice)) return result;
  // Some broadcasts mount the element behind a visible launch cover.
  // Never start an invisible element; the only permitted action here is a
  // WebDriver click on a visible, labelled, unobstructed player button.
  const frame = v.closest("#player, .player, #video_flash, .video_flash, .video-js, [data-player]");
  const rect = v.getBoundingClientRect();
  Object.assign(result, {
    video_has_layout: rect.width > 0 && rect.height > 0,
    video_onscreen: rect.right > 0 && rect.bottom > 0 && rect.left < innerWidth && rect.top < innerHeight,
    covered_player: Boolean(frame && area(frame) >= 320 * 180),
    visible_play_action: false
  });
  // A normal successful player still requires large, visible, advancing
  // frames. These observations alone can never mark a broadcast as passing.
  result.ready = v.readyState;
  result.source = ["empty", "attached", "loading", "no_source"][v.networkState];
  result.media_element_error = Boolean(v.error);
  if (!result.covered_player) return result;
  const view = frame.getBoundingClientRect();
  const top = document.elementFromPoint(
    (Math.max(view.left, 0) + Math.min(view.right, innerWidth)) / 2,
    (Math.max(view.top, 0) + Math.min(view.bottom, innerHeight)) / 2
  );
  const count = (selector, limit) =>
    [...frame.querySelectorAll(selector)].filter(el => area(el) >= limit).length;
  result.cover_images = count("img", 320 * 180);
  result.cover_canvases = count("canvas", 320 * 180);
  result.cover_controls = count('button,[role="button"]', 100);
  result.cover_center_inside = Boolean(top && frame.contains(top));
  result.cover_dialog = [...document.querySelectorAll('dialog[open], [aria-modal="true"]')]
    .some(el => area(el) >= 100);
  result.cover_visible_text = Boolean((frame.innerText || "").trim());
  result.cover_busy = Boolean(frame.getAttribute("aria-busy") === "true" ||
    count('[aria-busy="true"],[role="progressbar"]', 20));
  if (v.error) return result;
  const deny = /付费|充值|购买|会员|登录|登陆|验证|广告|版权|转播权|地区限制|授权|订阅|开通|协议|密码|扫码|sign[ -]?in|subscribe|purchase|payment|advertisement|restricted/i;
  result.cover_sensitive_notice = deny.test(frame.innerText || "");
  if (result.cover_sensitive_notice) return result;
  const targets = [];
  for (const el of frame.querySelectorAll('button, [role="button"]')) {
    if (el === v || el.contains(v) || el.disabled || area(el) < 100 ||
        el.closest('a, form, [aria-disabled="true"], [aria-hidden="true"], dialog, [role="dialog"], [inert]')) continue;
    const labels = [el.getAttribute('aria-label'), el.getAttribute('title'), el.innerText]
      .filter(Boolean).map(t => t.trim().replace(/\s+/g, ' ')).filter(Boolean);
    const label = /^(?:点击|单击|开始|继续|点击开始)?播放(?:直播|视频|本节目)?$|^(?:click to )?play(?: video)?$/i;
    if (!labels.length || !labels.every(t => label.test(t))) continue;
    if (deny.test([el.id,el.className,frame.id,frame.className].join(" "))) continue;
    const r = el.getBoundingClientRect(), page = frame.getBoundingClientRect();
    const x = r.left + r.width / 2, y = r.top + r.height / 2;
    if (x < page.left || x > page.right || y < page.top || y > page.bottom ||
        !el.contains(document.elementFromPoint(x, y))) continue;
    targets.push(el);
  }
  if (targets.length === 1) {
    result.play = targets[0];
    result.visible_play_action = true;
    result.trigger = "label";
  }
  return result;
}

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
