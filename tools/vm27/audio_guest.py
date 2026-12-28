"""Unprivileged level and hotkey checks on the disposable HDA/null-output VM."""
import json
import os
import re
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import time
import traceback


def require(ok):
    if not ok:
        raise RuntimeError('unexpected synthetic device state')


def main():
    dmi=Path('/sys/class/dmi/id')
    home=Path('/home/mingtester')
    receipt=json.loads(Path('/etc/ming-os-build.json').read_bytes())
    require((dmi/'product_name').read_text().strip()=='MingQAControls'
            and (dmi/'sys_vendor').read_text().strip()=='QEMU' and os.getuid()>=1000
            and Path.home()==home and home.stat().st_uid==os.getuid()
            and os.environ.get('XDG_CURRENT_DESKTOP')=='Ming' and receipt['profile']=='beta-candidate'
            and not Path('/run/live/medium').exists() and receipt['release_eligible'] is True
            and receipt['version']=='27.0.0-rc.3' and receipt['architecture']=='amd64'
            and re.fullmatch('[0-9a-f]{40}',receipt['source_commit'])
            and re.fullmatch('2700-rc3-'+receipt['source_commit'][:12]+r'-[0-9]{8}T[0-9]{6}Z',receipt['build_id'])
            and not (set(os.listdir('/sys/class/net'))-{'lo','clocklab0'}))
    os.umask(0o077)
    result={'passed':False}
    cache=home/'.cache'
    stage='start'
    try:
        sys.path.insert(0,'/usr/lib/ming-os')
        from ming_shell import levels27
        scripts=Path(__file__).resolve().parent
        acceptance=runpy.run_path(str(scripts/'controls.py'))
        time.sleep(7)
        stage='initial'
        def read():
            return levels27.read_control('volume')
        def wait_for(match,seconds=6):
            end=time.monotonic()+seconds
            while time.monotonic()<end:
                state=read()
                if state['ok'] and match(state):
                    return state
                time.sleep(.16)
            raise RuntimeError('audio state timeout')
        base=wait_for(lambda r:r['sink'].startswith('alsa_output.'),30)
        result['virtual_hda']=True
        result['backlight_missing']=not levels27.read_control('brightness')['ok']
        def traced(argv):
            rc,text=levels27.run(argv)
            if len(argv)>1 and argv[1].startswith('set-'):
                result['setter_rc']=rc
                result['backend_pulse']=argv[0]=='pactl'
            return rc,text
        stage='brightness'
        # In addition to requiring the real VM to report no backlight, run
        # the installed driver against an isolated stand-in with two panels.
        def unexpected_command(_argv):
            raise RuntimeError('no commands are allowed during the backlight simulation')
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder,'backlight')
            panel=Path(folder,'drm/card0-eDP-1')
            panel.mkdir(parents=True)
            (panel/'status').write_text('connected')
            for name,kind in [('first','firmware'),('panel','raw')]:
                light=root/name
                light.mkdir(parents=True)
                (light/'brightness').write_text('50')
                (light/'type').write_text(kind)
                (light/'max_brightness').write_text('100')
            (root/'panel/device').symlink_to(panel,target_is_directory=True)
            chosen=levels27.read_control('brightness',unexpected_command,root)
            require(chosen['device']=='panel')
            for value in (0,25,75,100):
                measured=levels27.write_control('brightness',value,unexpected_command,chosen['target'],fs_root=root)
                require(measured['ok'] and measured['level']==max(5,value)
                        and int((root/'panel/brightness').read_text())==max(5,value))
            (panel/'status').write_text('disconnected')
            require(not levels27.write_control('brightness',70,unexpected_command,chosen['target'],fs_root=root)['ok'])
            require((root/'first/brightness').read_text()=='50')
            result['simulated_backlight']=True
        stage='hda'
        for value in (0,25,75):
            state=levels27.write_control('volume',value,expected=base['target'],muted=False,runner=traced)
            time.sleep(.3)
            after=read()
            result['hda_'+str(value)]=state['level'] if state['available'] else -1
            result['after_'+str(value)]=after['level'] if after['available'] else -1
            result['hda_ok_'+str(value)]=bool(state['ok'] and after['ok'] and after['target']==base['target']
                    and abs(after['level']-value)<=1 and abs(state['level']-value)<=1)
        stage='synthetic'
        # Wait for WirePlumber to finish creating the two virtual routes.
        # A temporary monitor is always bound to one of our own null sinks.
        issues=[]
        with acceptance['null_pair']() as (names,choose):
            current=choose(names[0])
            target=current['target']
            # A newly created PipeWire node has no running graph yet. Establish
            # its format with one private monitor loop before measuring gain.
            result['reference_peak']=acceptance['monitor_peak'](names[0])
            time.sleep(.25)
            def measure(label,state,value=None,mute=False):
                result['read_'+label]=state.get('level') if state.get('available') else -1
                result['ok_'+label]=state['ok']
                result['same_'+label]=state.get('target')==target
                result['muted_'+label]=state['muted']
                if not (state['ok'] and state.get('target')==target and state['muted']==mute
                        and (value is None or abs(state['level']-value)<=1)):
                    issues.append(label)
                time.sleep(.25)
                stable=read()
                result['stable_'+label]=stable['level'] if stable['available'] else -1
                require(stable['target']==target)
                if stable['muted']!=mute or (value is not None and abs(stable['level']-value)>1):
                    issues.append('settled')
                try:
                    result['signal_'+label]=acceptance['monitor_peak'](names[0])
                except (AssertionError,subprocess.SubprocessError):
                    result['signal_'+label]=-1
            for value in (0,25,75):
                state=levels27.write_control('volume',value,expected=target,muted=False,runner=traced)
                measure(str(value),state,value)
            state=levels27.write_control('volume',None,expected=target,toggle=True)
            measure('mute',state,75,True)
            other=choose(names[1])
            blocked=levels27.write_control('volume',95,expected=target)
            result['guard']=not blocked['ok'] and blocked['level']==other['level']
            result['restored_mute']=choose(names[0])['muted']
        result['isolated_sinks_and_signal']=bool(not issues and result['signal_75']>result['signal_25']>0
                and result['signal_mute']==0 and result['signal_0']==0
                and result['guard'] and result['restored_mute'])
        stage='route'
        current=wait_for(lambda r:r['sink']==base['sink'])
        original=current['target']
        start=levels27.write_control('volume',25,expected=original,muted=False)
        result['initial']=start['level'] if start['available'] else -1
        result['initial_ok']=start['ok']
        require(start['ok'] and abs(start['level']-25)<=1 and not start['muted'])
        result['initial']=start['level']
        stage='hotkey'
        def key(name):
            subprocess.run(['xdotool','key',name],check=True,timeout=3)
        key('XF86AudioRaiseVolume')
        higher=wait_for(lambda r:r['target']==original and r['level']>=29)
        result['up']=higher['level']
        key('XF86AudioLowerVolume')
        lower=wait_for(lambda r:r['target']==original and abs(r['level']-25)<=1)
        result['down']=lower['level']
        key('XF86AudioMute')
        wait_for(lambda r:r['target']==original and r['muted'])
        key('XF86AudioMute')
        wait_for(lambda r:r['target']==original and not r['muted'])
        result['toggle_confirmed']=True
        stage='panel'
        with (cache/'probe-levels-ready').open('x'):
            pass
        high=wait_for(lambda r:r['target']==original and 65<=r['level']<=85 and not r['muted'],75)
        result['panel_high']=high['level']
        low=wait_for(lambda r:r['target']==original and 15<=r['level']<=33 and not r['muted'],35)
        result['panel_low']=low['level']
        # Keep the real low value on screen until the host has recorded it.
        time.sleep(5)
        stage='restart'
        subprocess.run(['systemctl','--user','restart','pipewire-pulse.service'],timeout=16,check=True)
        new=wait_for(lambda r:r['sink']==base['sink'],24)
        changed=levels27.write_control('volume',35,expected=new['target'],muted=False)
        require(changed['ok'] and abs(changed['level']-35)<=1)
        time.sleep(.3)
        require(abs(read()['level']-35)<=1)
        result['pulse_restart']=True
        result['passed']=(result['isolated_sinks_and_signal'] and result['backlight_missing']
                and all(result['hda_ok_'+x] for x in ('0','25','75')))
    except Exception as exc:
        result.update(failure=stage,exception=type(exc).__name__,
                      lines=[frame.lineno for frame in traceback.extract_tb(exc.__traceback__)][-6:])
    with (cache/'probe-levels.json').open('x') as stream:
        json.dump(result,stream)


if __name__=='__main__':
    main()
