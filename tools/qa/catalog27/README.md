# Debian catalog desktop checks

This isolated test checks the four catalog package identities against signed Debian 13
APT indices and exercises the package desktop entry on an independent amd64 Xvfb
screen. Each package runs separately with a fresh non-root UID, DBus session,
2 GiB RAM limit, two CPUs, and networking disabled during application runtime.
No host display/socket/audio or personal directories are mounted. Installation uses
the same no-recommends policy as Ming Store. The screen recorder check only opens its
virtual desktop UI; recording, audio input and system-wide integrations are outside
this check. The video fixture is generated from original solid-color blocks with no
audio track.

On an amd64 Docker host, from the checkout:

```sh
RUNNER_TEMP="$(mktemp -d)" bash tools/qa/catalog27/run
```

The action runs only on the RC2 branch when the request path changes.
Each package report records actual package identity, installed candidate version,
architecture, owned desktop file, visible attributable window, clean close,
and package purge. The summary requires every package to pass these lifecycle
checks. A feature probe separately checks for the generated image colors on the
movie/album windows and uses OCR before and after entering 2+3 in the calculator.
Those probes may remain unconfirmed, and visible fixture colors alone do not prove
motion, decoder acceleration, or video playback controls. A package which fails to
build, run, close or remove cannot pass. Screenshots come from the synthetic desktop;
the action retains JSON and a single review screenshot per application. No downloaded
application binaries or private input are exported as artifacts.

These checks do not install or run the Ming Store inside a system image and cannot
establish full store integration, real desktop-session dependencies, graphics
acceleration, real hardware support, or non-amd64 availability.
