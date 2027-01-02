"""Observe a stock ESR first frame, on the same CI host before Ming policies.

This is a control only. It cannot mark a 30 minute live check as successful.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def measure():
    here = Path(__file__).resolve().parent
    sys.path.insert(0, str(here))
    import playback as player
    home = Path.home()
    if (os.getuid()==0 or home!=Path(os.environ.get("TMPDIR","")) or not home.match("/tmp/ming-baseline-*")
            or not os.environ.get('DISPLAY') or os.environ.get('MING_LIVE_CHANNEL')!='cctv1'
            or Path('/etc/firefox-esr/policies/policies.json').exists()):
        raise RuntimeError("not a clean CI profile")
    with player.process('pulseaudio','-n','--daemonize=no','--exit-idle-time=-1',
                        '-L','module-native-protocol-unix','-L','module-null-sink sink_name=ming'), \
            player.firefox(home/'profile') as driver:
        baseline = player.evaluate(player.start_channel,driver)
        stats = driver.command('ExecuteScript', script="""
          const videos = Array.from(document.querySelectorAll('video'));
          return {documentComplete:document.readyState==='complete', videos:videos.length,
                  visibleVideos:videos.filter(v=>v.clientWidth>320 && v.clientHeight>180).length,
                  iframes:document.querySelectorAll('iframe').length,
                  hasBody:!!document.body, visible:!document.hidden};
          """,args=[], sandbox='media',newSandbox=True)['value']
        return dict(scope='unmodified-esr-start-only',acceptance=False,
                    observation=baseline, counts=stats, **player.component_status(home/'profile'))


if __name__=='__main__':
    if not (sys.flags.isolated and os.getuid()!=0 and Path('/.dockerenv').is_file()):
        raise SystemExit(2)
    if sys.argv[1:]==['--child']:
        print(json.dumps(measure(),ensure_ascii=True))
    elif not sys.argv[1:] and os.environ.get('MING_DISPOSABLE_X11')=='1':
        with tempfile.TemporaryDirectory(dir='/tmp',prefix='ming-baseline-') as tmp:
            (Path(tmp)/'runtime').mkdir(mode=0o700)
            env=dict(HOME=tmp,TMPDIR=tmp,XDG_RUNTIME_DIR=tmp+'/runtime',LANG='C.UTF-8',
                     MING_LIVE_CHANNEL='cctv1',PATH='/usr/bin:/bin')
            subprocess.run(['xvfb-run','-a','-s','-screen 0 1440x900x24 -nolisten tcp',
                            'dbus-run-session','--',sys.executable,'-IB',str(Path(__file__).resolve()),'--child'],
                           env=env,check=True,timeout=180,stderr=subprocess.DEVNULL)
    else:
        raise SystemExit(2)
