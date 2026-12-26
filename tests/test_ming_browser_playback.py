"""Offline Ruoheng playback tests. The opt-in ESR test requires a disposable Debian guest."""
import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import queue
import secrets
import shutil
import subprocess
import threading

import pytest


ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT / "apps/ming-browser/extension"
PROBE = EXT / "content_scripts/playback.js"


def test_video_diagnostics_only_touch_the_selected_video_on_request():
    node = shutil.which("node") or pytest.skip("requires node")
    subprocess.run([node, "-e", r"""
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const document = {hidden: false, querySelectorAll: () => []};
const context = vm.createContext({document, location:{protocol:"https:"},
  crypto:require("node:crypto").webcrypto, MediaSource:{isTypeSupported: () => true}});
const probe = () => vm.runInContext(fs.readFileSync(process.argv[1],"utf8"), context);
const main = {clientWidth:640, clientHeight:360, videoWidth:640, videoHeight:360,
  paused:true, controls:false, isConnected:true, ownerDocument:document,
  getVideoPlaybackQuality: () => ({totalVideoFrames:120,droppedVideoFrames:13}),
  get currentSrc() { throw new Error("media URL must not be read"); }};
assert.equal(probe().state, "missing");
const thumb = {clientWidth:32, clientHeight:24};
document.querySelectorAll = () => [thumb,main];
const report = probe();
assert.equal(report.state,"paused");
assert.equal(report.dropped,13);
assert.equal(main.controls,false);
assert.equal(context.mingVideoControls("invalid"),false);
const fresh = probe();
assert.equal(context.mingVideoControls(report.controlsId),false);
main.isConnected = false;
assert.equal(context.mingVideoControls(fresh.controlsId),false);
main.isConnected = true;
assert.equal(context.mingVideoControls(fresh.controlsId),true);
assert.equal(main.controls,true);
assert.equal(main.paused,true);
assert.equal(thumb.controls,undefined);
main.paused = false;
main.readyState = 2;
assert.equal(probe().state,"waiting");
main.readyState = 4;
assert.equal(probe().state,"playing");
for (const [code, name] of ["aborted","network","decode","format"].entries()) {
  main.error = {code:code+1};
  assert.equal(probe().state,name);
}
context.navigator = {onLine:true};
main.error = null;
main.currentTime = 4;
main.duration = Infinity;
main.buffered = {length:2,start:i=>[0,10][i],end:i=>[5.25,35][i]};
assert.equal(probe().ahead, 1.3);
assert.equal(probe().live, true);
main.currentTime = 7;
assert.equal(probe().ahead, 0);
context.navigator.onLine = false;
assert.equal(probe().offline, true);
document.hidden = true;
assert.equal(probe(), null);
""", PROBE], check=True, timeout=15)


PAGE = """<!doctype html><meta charset="utf-8">
<video width="320" height="180" muted playsinline></video>
<script>
const video = document.querySelector("video");
const start = performance.now();
let firstFrameMs;
video.requestVideoFrameCallback(() => {firstFrameMs = Math.round(performance.now() - start);});
function report(result) {
  return fetch(location.pathname, {method:"POST", body:JSON.stringify(result)});
}
video.onerror = () => report({error:"media", code:video.error.code});
async function play() {
  const media = new MediaSource();
  video.src = URL.createObjectURL(media);
  await new Promise(resolve => media.addEventListener("sourceopen", resolve, {once:true}));
  const buffer = media.addSourceBuffer('video/mp4; codecs="avc1.42C028, mp4a.40.2"');
  buffer.onerror = () => report({error:"source buffer"});
  const bytes = Uint8Array.from(atob("SAMPLE"), c => c.charCodeAt(0));
  buffer.appendBuffer(bytes);
  await new Promise(resolve => buffer.addEventListener("updateend", resolve, {once:true}));
  media.endOfStream();
  await video.play();
  await new Promise(resolve => video.addEventListener("ended", resolve, {once:true}));
  const status = PROBE
  await report({status, firstFrameMs, elapsed:video.currentTime});
}
play().catch(e => report({error:e.name}));
</script>"""


@pytest.mark.skipif(os.getenv("MING_BROWSER_VIDEO_TEST") != "1", reason="opt in on disposable Debian")
@pytest.mark.parametrize("width,height,seconds", [(320,180,3), (1280,720,12), (1920,1080,12)])
def test_esr_decodes_synthetic_silent_fragmented_mp4(tmp_path, width, height, seconds):
    # No external fixture, personal profile, automation port or sandbox exceptions.
    sample = subprocess.check_output([
        "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s={width}x{height}:r=24",
        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", str(seconds),
        "-c:v", "libx264", "-threads", "1", "-profile:v", "baseline", "-level:v", "4.0", "-preset", "ultrafast", "-crf", "32",
        "-pix_fmt", "yuv420p", "-g", "24", "-c:a", "aac", "-movflags", "frag_keyframe+empty_moov+default_base_moof",
        "-f", "mp4", "pipe:1",
    ], timeout=30)
    page = PAGE.replace("SAMPLE", base64.b64encode(sample).decode()).replace("PROBE", PROBE.read_text()).encode()
    path = "/" + secrets.token_hex(16)
    results = queue.Queue()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != path:
                return self.send_error(404)
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)

        def do_POST(self):
            size = int(self.headers.get("Content-Length", "0"))
            if self.path != path or not 0 < size <= 4096:
                return self.send_error(400)
            data = json.loads(self.rfile.read(size))
            self.send_response(204)
            self.end_headers()
            results.put(data)

        def log_message(self, *_):
            pass

    profile = tmp_path / "profile"
    profile.mkdir()
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "LANG": "C.UTF-8"}
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}{path}"
        with subprocess.Popen(["firefox-esr", "-headless", "-no-remote", "-profile", profile, url], env=env) as proc:
            try:
                result = results.get(timeout=60)
            finally:
                server.shutdown()
                proc.terminate()
                try:
                    proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    proc.kill()
    print("Ruoheng ESR synthetic media", result)
    assert "error" not in result
    status = result["status"]
    assert status["state"] == "ended" and result["elapsed"] >= seconds - .2
    assert status["h264"] and status["aac"]
    assert (status["width"], status["height"]) == (width, height)
    assert status["total"] - status["dropped"] >= 12 * seconds
    assert result["firstFrameMs"] >= 0
