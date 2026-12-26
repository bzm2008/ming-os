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
  const quality = video.getVideoPlaybackQuality();
  report.total = quality.totalVideoFrames;
  report.dropped = quality.droppedVideoFrames;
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
