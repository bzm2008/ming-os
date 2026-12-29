# Native Chinese market usability check

This test creates two real GTK4 windows through the repository's Ming Store
`_build_window()` entry point and loads the same application CSS as the normal
GUI. It uses the checked-in real catalog and its real provider/availability
logic. No fabricated application records or package releases are used. It
tests the application's Gtk.SearchEntry, sidebar selection, category action
buttons, result cards, detail actions and back navigation. The external browser
handoff alone is intercepted to assert its exact HTTPS destination. Package
transactions and external network actions are forbidden.

Run on an amd64 Docker host with a non-root caller and sufficient disk space:

```bash
mkdir /tmp/ming-market-gtk-proof
docker build --build-arg LAB_UID="$(id -u)" -t ming-market27:lab - < tools/qa/market27/Dockerfile
docker run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
  --memory=2g --cpus=2 --pids-limit=200 --shm-size=128m \
  --tmpfs /tmp:rw,nosuid,nodev,mode=1777,size=512m \
  -v "$PWD:/code:ro" -v /tmp/ming-market-gtk-proof:/proof:rw \
  ming-market27:lab bash /code/tools/qa/market27/run.sh
```

The preparation step installs only lab dependencies; the running container has
no network or host account context, with disposable private settings and an
unprivileged UID. The workflow intentionally triggers only when a nonempty
`tools/qa/market27/request` changes on the release development branch.

Evidence in each case includes source hashes, query/heading/title readback,
category entry, buttons and actual official URL handed to the intercepted
browser launch, Pango glyph/ellipsis/layout observations, timing, and original
Xvfb PNG screenshots. Search timings include GTK's input debounce and do not
represent physical-device rendering latency. The 200% case sets and reads back
the standard desktop text-scaling setting; `summary.json` checks actual Pango
font size across cases separately. That observation can fail even if catalog
functional checks pass, for example because application CSS uses fixed sizes.
Ellipsized list labels are reported even when their full native details remain
available. Sources with reviewed package pins may show an enabled installation
button; website-only sources must expose no installation, local-DEB, or removal
buttons. No installation, download, website availability, or application
compatibility is claimed from these UI checks.
