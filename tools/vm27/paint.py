"""Estimate first stable paint from guest pixels. No in-guest instrumentation."""
import json
import time
from PIL import Image, ImageChops, ImageStat


def thumbnail(frame):
    with Image.open(frame) as image:
        if image.size != (1280, 800):
            raise RuntimeError('unexpected display resolution')
        # Do not count the clock, Dock, pointer over its icon, or side icons.
        return image.crop((128, 48, 1096, 667)).convert('RGB').resize((242, 155))


def change(one, other):
    return sum(ImageStat.Stat(ImageChops.difference(one, other)).mean) / 3


def measurement(points, final):
    prior = change(points[0][1], final)
    limit = min(3.5, prior * .1)
    if prior < 12 or len(points) < 3:
        raise RuntimeError('inadequate application contrast')
    deltas = [(stamp, round(change(frame, final), 3)) for stamp, frame in points]
    candidates = [n for n in range(1,len(deltas)-1)
                  if all(d <= limit for _,d in deltas[n:n+2])]
    if not candidates:
        raise RuntimeError('no two stable frames matched the OCR-confirmed window')
    match = candidates[0]
    return dict(earliest_stable_ms=deltas[match][0], initial_delta=round(prior, 3),
                tolerance=round(limit, 4), observations=deltas, within_2s=deltas[match][0] <= 2000)


def open_window(vm, name, x, y, pattern):
    path = vm.work/'observed.ppm'
    def observe():
        vm.call('screendump',filename=str(path))
        return thumbnail(path)
    points=[(0,observe())]
    # Start when QMP receives the left button release; pointer movement is
    # excluded. Keep all measurements within the guest's first login.
    vm.click(x, y)
    start=vm.released
    until=start+3.6
    while time.monotonic()<until:
        frame=observe()
        points.append((round((time.monotonic()-start)*1000),frame))
        time.sleep(.085)
    vm.wait(name,pattern,28,1)
    for _ in range(3):
        frame=observe()
        points.append((round((time.monotonic()-start)*1000),frame))
        time.sleep(.1)
    path = vm.out / (name + '.png')
    result=measurement(points,thumbnail(path))
    # Validate only after timing the two stable paints. Keep the existing
    # independent OCR and timing gates for both the normal and CPU labs.
    kind = name.split('-')[-1]
    version = json.loads((vm.out / 'build.json').read_text())['version']
    if kind in ('settings', 'files') and version.startswith('27.0.0-rc.'):
        from coordinates import app_origin, settings_origin
        from qinglan_pixels import brand
        with Image.open(path) as image:
            if kind == 'settings':
                result['origin'] = settings_origin(image, require_gear=True)
            else:
                result['origin'] = app_origin(path, 1010)
                if not brand(image, kind, result['origin']):
                    raise RuntimeError('unverified Files header')
            result['brand_verified'] = True
    target=vm.out/'window-timing.json'
    data=json.loads(target.read_text()) if target.exists() else {}
    data[name]=result
    target.write_text(json.dumps(data,indent=2))
    print('First stable GUI appearance',name,result['earliest_stable_ms'],'ms',flush=True)
