# Ming Recorder

GTK4 screen recorder and MLT timeline editor for Ming OS (Debian 13). The P0 port replaces DogSC's AVFoundation capture/writer and SwiftUI surface with PipeWire/XDG Desktop Portal, GStreamer, FFmpeg and GTK4. MLT remains the editing engine.

## Install

```bash
sudo apt install ffmpeg python3-mlt \
  python3-gi gir1.2-gtk-4.0 gir1.2-gstreamer-1.0 \
  gstreamer1.0-tools gstreamer1.0-pipewire gstreamer1.0-plugins-base \
  gstreamer1.0-plugins-good pipewire pipewire-pulse pulseaudio-utils xdg-desktop-portal
```

The Debian Python MLT module is `mlt7`. Wayland requires a ScreenCast portal backend that matches the desktop. X11 uses PipeWire with a ScreenCast portal and falls back to capturing the whole X11 desktop if the portal has no ScreenCast support. Cancelling or denying the system prompt ends the request.

Run with `/usr/bin/python3 apps/ming-recorder/main.py` as your desktop user. Ming OS image builds install the launcher and its Python modules.

## Use

Choose **Record** and select a screen or window if the system prompts you. **Pause** and **Stop** are available while recording. The live preview shows what is being captured. **Stop** saves an MP4 under `~/Videos/Ming Recorder` and adds it to the timeline. An available PulseAudio monitor supplies system output audio. **Open video** adds a local source. Select a clip to split it at its midpoint, remove it, move it in the playlist, or set its source In/Out frames. Enter a filename ending in `.mp4` or `.webm` in the export dialog.

## Port status

- The port covers DogSC's core recording and single-track editing workflow. Capture is capped at 1080p30 and the MLT export profile is 720p30. The AAC track contains silence if system output audio is unavailable.
- P1 not included: Whisper/SiliconCloud subtitles and visual effects.
- P2 not included: motion tracking, HTML effects, and MCP.
- Camera recording, microphone selection, undo, project persistence, drag trim handles, and frame-accurate transport scrubbing are not part of this P0 port.

## Verification

Run `python3 -m pytest -q tests/test_ming_recorder_*.py`. With system dependencies installed, the integration tests run synthetic capture through FFmpeg and export a trimmed MLT playlist in both formats. In a graphical Ming OS session, verify the portal picker, live preview, pause/resume, audio, and output duration. Repeat on X11 and Wayland and measure peak memory on a 4 GB target.
