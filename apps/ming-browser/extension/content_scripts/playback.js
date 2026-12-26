// Injected on an explicit sidebar request in the active tab's top frame only.
(() => {
  "use strict";
  if (!/^https?:$/.test(location.protocol) || document.hidden) return null;
  let video;
  let largest = 0;
  for (const candidate of document.querySelectorAll("video")) {
    const area = candidate.clientWidth * candidate.clientHeight;
    if (area > largest) {
      video = candidate;
      largest = area;
    }
  }
  const supports = type => Boolean(globalThis.MediaSource?.isTypeSupported(type));
  const report = {
    h264: supports('video/mp4; codecs="avc1.42E01E"'),
    aac: supports('audio/mp4; codecs="mp4a.40.2"'),
    state: "missing"
  };
  delete globalThis.mingVideoControls;
  if (!video) return report;
  report.state = video.error ? (["unknown", "aborted", "network", "decode", "format"][video.error.code] || "unknown")
    : video.ended ? "ended" : video.paused ? "paused" : video.readyState < 3 ? "waiting" : "playing";
  report.width = video.videoWidth;
  report.height = video.videoHeight;
  // A later buffered range does not help if playback is stuck in a gap.
  // Return only aggregate timing. Never inspect or transmit a media URL.
  const at = video.currentTime;
  const ranges = video.buffered;
  if (ranges && Number.isFinite(at)) {
    report.ahead = 0;
    for (let i = 0; i < ranges.length; i++) {
      if (ranges.start(i) <= at && at < ranges.end(i)) {
        report.ahead = Math.round((ranges.end(i) - at) * 10) / 10;
        break;
      }
    }
    report.live = video.duration === Infinity;
    report.offline = navigator.onLine === false;
  }
  const quality = video.getVideoPlaybackQuality?.() || {};
  report.total = quality.totalVideoFrames || 0;
  report.dropped = quality.droppedVideoFrames || 0;
  if (!video.controls) {
    // Match the same document and element. Never call play() or change mute.
    const id = crypto.getRandomValues(new Uint32Array(4)).join("-");
    const target = new WeakRef(video);
    globalThis.mingVideoControls = token => {
      const player = target.deref();
      if (token !== id || document.hidden || !player?.isConnected || player.ownerDocument !== document) return false;
      player.controls = true;
      delete globalThis.mingVideoControls;
      return true;
    };
    report.controlsId = id;
  }
  return report;
})();
