"""Verify catalog sources in a new CI container. No production uploads or keys."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import urllib.request

BASE=Path('assets').resolve()
OUT=Path('/tmp/distribution')
RELEASE='ming-os-26.4.5-preview-components-r2'
KEY_HASH='624b170440d8819398594b2eb83cdebe410aa4376bc6c2760f84c7769adc0976'
sys.path.insert(0,'apps/ming-mirrors')
import mirrors as m

def load(name):
    spec=importlib.util.spec_from_file_location(name,BASE/(name+'.py'))
    mod=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

def run(argv,timeout=150):
    return subprocess.check_output(argv,stderr=subprocess.STDOUT,timeout=timeout,universal_newlines=True,errors='replace')

def apt_download(folder, key, source):
    work=folder/key
    work.mkdir()
    work.chmod(0o755)
    (work/'lists/partial').mkdir(parents=True)
    listing=work/'debian.list'
    listing.write_text(source)
    options=['-o','Dir::Etc::sourcelist='+str(listing),'-o','Dir::Etc::sourceparts=-',
             '-o','Dir::State::lists='+str(work/'lists'),'-o','Acquire::Retries=1',
             '-o','Acquire::https::Timeout=12','-o','Acquire::Languages=none',
             '-o','APT::Update::Error-Mode=any']
    output=run(['apt-get',*options,'update'])
    assert 'InRelease' in output
    subprocess.run(['apt-get',*options,'download','hello'],cwd=work,check=True,timeout=80)
    deb,=work.glob('hello_*.deb')
    assert run(['dpkg-deb','-f',deb,'Package']).strip()=='hello'
    run(['apt-get','--no-remove','--no-install-recommends','-y','install',deb])
    assert 'Hello' in run(['/usr/bin/hello'])
    run(['apt-get','remove','--no-auto-remove','-y','hello'])
    assert not Path('/usr/bin/hello').exists()
    return dict(download=deb.name, sha256=hashlib.sha256(deb.read_bytes()).hexdigest(),installed=True,ran=True,removed=True)

def debian(folder):
    results=m.measure()
    for entry in results:
        print(entry,flush=True)
        if entry['ok']:
            key=entry['id']
            try:
                source=''.join(f'deb [signed-by={m.ARCHIVE_KEYS}] {m.MIRRORS[key][2 if suite.endswith("security") else 1]} {suite} main\n'
                               for suite in m.SUITES)
                entry.update(apt_download(folder,key,source))
            except Exception as exc:
                entry.update(download_error=type(exc).__name__)
                print('direct mirror failed',key,type(exc).__name__,flush=True)
    (OUT/'debian.json').write_text(json.dumps(results,indent=2))
    assert any(r.get('ran') for r in results if r['id']=='debian'), 'Debian direct download not verified'
    # Test the same list URI and native retry method used on installed systems.
    # First choice is an unavailable local directory for this test only.
    for archive,body in m.paths('auto',m.preferred(results)).items():
        (folder/('auto-'+archive+'.list')).write_text(
            'file:/tmp/ming-repo-intentionally-absent/\tpriority:0\n'+body)
    tested=apt_download(folder,'fallback',m.render('auto',folder))
    (OUT/'fallback.json').write_text(json.dumps(tested,indent=2))

def check_deb(item,folder,hosts,mirror_urls=()):
    path=folder/item['artifact_filename']
    agent=core.SecureDownloader(allowed_hosts=set(hosts),redirect_hosts={'release-assets.githubusercontent.com'},
                                timeout=45,attempts=2,max_bytes=256*1024*1024)
    agent.download(item['download_url'],path,item['sha256'],mirrors=mirror_urls)
    assert hashlib.sha256(path.read_bytes()).hexdigest()==item['sha256']
    for field,value in [('Package',item['package_name']),('Version',item['version']),
                        ('Architecture',item['resolved_architecture'])]:
        assert run(['dpkg-deb','-f',path,field]).strip()==value,field
    return path

def official(folder):
    for name in ['ming-official.json','ming-official.json.minisig']:
        url='https://github.com/bzm2008/ming-os/releases/download/'+RELEASE+'/'+name
        subprocess.run(['curl','--fail','--retry','3','--silent','--show-error','-L','--proto-redir','=https',
                        '-o',folder/name,url],check=True,timeout=80)
    provider=core.MingOfficialProvider(folder,public_key_path=BASE/'trusted-keys/ming-official-catalog.minisign.pub',
                                      public_key_sha256=KEY_HASH)
    items=provider.refresh_catalog()
    assert len(items)>=3
    proofs=[]
    for record in items:
        item=provider.resolve(record['app_id'])
        assert item['release_tag']==RELEASE
        deb=check_deb(item,folder,['github.com'])
        proofs.append(dict(package=item['package_name'],filename=deb.name,sha256=item['sha256'],version=item['version']))
    (OUT/'ming-legacy.json').write_text(json.dumps(proofs,indent=2))
    print('Ming signed legacy feed: verified metadata and real packages only, no downgrade',len(proofs))

def spark(folder):
    key=folder/'spark.gpg'
    subprocess.run(['gpg','--batch','--dearmor','--output',key,BASE/'trusted-keys/spark-store.asc'],check=True)
    assert hashlib.sha256(key.read_bytes()).hexdigest()=='49dfc2d391822e0e50ac9d79b94ff2b5a4ebebff9939cea056733fef01b9baa4'
    provider=core.SparkPublicProvider(cache_root=folder/'cache',categories=['tools'],keyring_path=key,
             config_path=BASE/'ming-store-catalog/spark-public.json',fetch_timeout=22,refresh_timeout=120)
    items=provider.refresh_catalog()
    assert provider.cache_trusted and provider.catalog_state=='ready'
    item=provider.resolve('spark-pomodoro')
    item['sha256']=item['identity']['sha256']
    deb=check_deb(item,folder,core.SPARK_ALLOWED_HOSTS,core.spark_artifact_urls(item['download_url'])[1:])
    proof=dict(origin=provider.base_url,verified=True,entries=len(items),filename=deb.name,sha256=item['sha256'])
    (OUT/'spark.json').write_text(json.dumps(proof,indent=2))
    # Only this pre-reviewed, fixed artifact is eligible for the launch test.
    if item['sha256']!='0212c9cf209ff45bf4f226eafbec07699ed256bcf4590335e31550a2500e20c8':
        raise ValueError('upstream package changed, review required')
    application(deb,item['package_name'],'spark',proof)

def vendor(folder):
    provider=core.VendorOfficialProvider(BASE/'ming-store-catalog')
    item=provider.resolve('dbeaver')
    deb=check_deb(item,folder,['github.com'])
    proof=dict(package=item['package_name'],filename=deb.name,sha256=item['sha256'],verified=True)
    (OUT/'vendor.json').write_text(json.dumps(proof,indent=2))
    application(deb,item['package_name'],'vendor',proof)

def application(deb,package,key,proof):
    try:
        run(['apt-get','--no-install-recommends','--no-remove','-y','install',deb],timeout=360)
    except subprocess.CalledProcessError as e:
        print(e.output[-700:])
        raise
    proof['installed']=True
    entries=[p for p in run(['dpkg-query','-L',package]).splitlines() if p.startswith('/usr/share/applications/') and p.endswith('.desktop')]
    proof['desktop_ids']=[Path(p).name for p in entries]
    (OUT/(key+'.json')).write_text(json.dumps(proof,indent=2))
    assert entries
    # No account, real display, forwarded bus or user documents in this disposable machine.
    run(['runuser','-u','mingtest','--','env','HOME=/home/mingtest','QT_QPA_PLATFORM=xcb',
         'xvfb-run','-a','-s','-screen 0 1280x800x24','dbus-run-session','--','bash','-ec',
         """gio launch "$1"
# Require a full application-sized window, not the 600x300 DBeaver splash.
ready(){
    xwininfo -root -tree | grep -Ei '([78][0-9]{2}|9[0-9]{2}|[1-9][0-9]{3})x([4-9][0-9]{2}|1[0-9]{3})[+-]' >/dev/null
}
for n in {1..60}; do
    sleep 1
    if ready; then
       sleep 5
       ready || continue
       import -window root "$2"
       exit 0
    fi
done
exit 1""",'bash',entries[0],'/home/mingtest/'+key+'.png'],timeout=90)
    import shutil
    shutil.copyfile('/home/mingtest/'+key+'.png',OUT/(key+'.png'))
    proof['x11_window']=True
    proof['window_min_size']=[700,400]
    proof['steady_seconds']=5
    run(['apt-get','-y','--no-auto-remove','remove',package])
    proof['removed']=not any(Path(p).exists() for p in entries)
    assert proof['removed']
    (OUT/(key+'.json')).write_text(json.dumps(proof,indent=2))


if __name__=='__main__':
    assert os.getenv('GITHUB_ACTIONS')=='true' and Path('/.dockerenv').is_file()
    OUT.mkdir(exist_ok=True)
    core=load('ming-store-core')
    errors=[]
    for name,method in [('debian',debian),('official',official),('spark',spark),('vendor',vendor)]:
        with tempfile.TemporaryDirectory() as temp:
            folder=Path(temp)
            folder.chmod(0o755)
            try:
                method(folder)
                print('PASS',name,flush=True)
            except Exception as error:
                errors.append(name)
                import traceback
                print(name,'failure',type(error).__name__,flush=True)
                traceback.print_tb(error.__traceback__)
                if isinstance(error, (core.ProviderUnavailable,core.IntegrityError,AssertionError)):
                    print(str(error)[:140])
    if errors:
        print('Not verified:',errors)
        raise SystemExit(1)
