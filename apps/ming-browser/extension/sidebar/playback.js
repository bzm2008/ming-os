"use strict";

(() => {
  const check = byId("playback-check");
  const controls = byId("playback-controls");
  const output = byId("playback-status");
  const messages = {
    missing: "未找到可见视频。请等待播放器加载，或打开原始直播页。嵌入框架不在检查范围内。",
    paused: "视频已暂停。请在网页上点击播放；若没有播放键，可尝试原生控件。",
    ended: "播放已结束。请核对直播时段。",
    playing: "播放器处于播放状态。",
    waiting: "正在等待数据。请检查网络，或在直播页选择标清。",
    aborted: "加载已中止。请在直播页重新播放。",
    network: "媒体网络错误。请检查连接和网站服务状态。",
    decode: "视频解码失败。请尝试标清，检查系统解码器和显卡驱动。",
    format: "媒体源不可用或格式不受支持。请检查直播页提供的清晰度和访问条件。",
    unknown: "播放器报告了未知错误。"
  };
  let controlsId;
  const clear = () => {
    output.textContent = "";
    controls.hidden = true;
    controlsId = undefined;
    check.disabled = false;
  };
  browser.tabs.onActivated.addListener(info => {
    if (info.windowId === windowId) clear();
  });
  browser.tabs.onUpdated.addListener((id, changes) => {
    if (id === tabId && (changes.status === "loading" || changes.url)) clear();
  });

  async function run(showControls) {
    const attempt = generation;
    const id = controlsId;
    clear();
    check.disabled = true;
    output.textContent = "正在检查…";
    try {
      await ready;
      const [tab] = await browser.tabs.query({windowId, active: true});
      if (attempt !== generation) return;
      if (!tab || tab.id !== tabId || tab.incognito) throw new Error();
      const script = showControls
        ? {code: `globalThis.mingVideoControls?.(${JSON.stringify(id)})`}
        : {file: "content_scripts/playback.js"};
      const [result] = await browser.tabs.executeScript(tabId, {...script, frameId: 0});
      if (attempt !== generation) return;
      if (showControls) {
        output.textContent = result ? "已启用原生控件，请在视频上点击播放。刷新网页可恢复。" : "播放器已变化，请重新检查。";
        return;
      }
      if (!result) throw new Error();
      const parts = [messages[result.state]];
      if (result.width) parts.push(`${result.width} × ${result.height}，累计丢帧 ${result.dropped} / ${result.total}。`);
      if (result.offline) {
        parts.push("当前网络处于离线状态，请先恢复连接。");
      } else if (["playing", "waiting"].includes(result.state)) {
        if (Number.isFinite(result.ahead)) parts.push(`${result.live ? "直播" : "视频"}已缓冲 ${result.ahead} 秒。`);
        if (result.state === "waiting" && result.ahead < 0.5)
          parts.push("当前位置没有足够数据，请检查网络或降低直播清晰度。");
        else if (result.total >= 30 && result.dropped / result.total >= 0.1)
          parts.push(result.height > 720 ? "丢帧较多，建议切换到 720p 并关闭空闲标签。" : "丢帧较多，建议选择标清或关闭空闲标签。");
      }
      const unsupported = [!result.h264 && "H.264", !result.aac && "AAC"].filter(Boolean);
      parts.push(unsupported.length ? `浏览器未报告支持 ${unsupported.join("、")} 分段播放，请检查系统更新。` : "浏览器报告支持 H.264 和 AAC 分段播放。");
      output.textContent = parts.join(" ");
      controlsId = result.controlsId;
      controls.hidden = !controlsId;
    } catch {
      if (attempt === generation) output.textContent = "请在普通网页上点击工具栏的若蘅，授权后再试。";
    } finally {
      if (attempt === generation) check.disabled = false;
    }
  }
  check.addEventListener("click", () => run(false));
  controls.addEventListener("click", () => run(true));
})();
