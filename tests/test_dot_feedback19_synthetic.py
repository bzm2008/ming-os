"""Synthetic local *harness* integration. Never evidence of real VM UI/release."""
from contextlib import ExitStack, contextmanager
from pathlib import Path
from types import SimpleNamespace as N, ModuleType
from unittest.mock import patch
import importlib.util,io,json,os,pwd,re,socket,sys,tempfile,unittest,zipfile
from PIL import Image,ImageDraw
ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'tools/qa/dot-feedback19'
sys.path.insert(0,str(BASE))
import case as c
import guest as q
import setup as root
import host as h
import ui_evidence as evidence

class FakeGS:
    """Host readback interface delegates actual local test file reads/hashes."""
    def __init__(self,status):self.status=status
    def path(self,p):return self.status if str(p)=='/var/lib/dpkg/status' else Path(p)
    def statns(self,p):
        s=self.path(p).stat()
        return dict(st_uid=0 if self.path(p).name in ('ready.json','fat-teardown.json') else s.st_uid,st_nlink=s.st_nlink,st_size=s.st_size,st_mode=s.st_mode,st_dev=s.st_dev,st_ino=s.st_ino)
    def is_file(self,p):return self.path(p).is_file()
    def is_dir(self,p):return self.path(p).is_dir()
    def ls(self,p):return sorted(x.name for x in self.path(p).iterdir())
    def is_symlink(self,p):return self.path(p).is_symlink()
    def realpath(self,p):return str(self.path(p).resolve())
    def read_file(self,p):return self.path(p).read_bytes()
    def filesize(self,p):return self.path(p).stat().st_size
    def checksum(self,algo,p):assert algo=='sha256';return c.digest(self.path(p))
    def exists(self,p):return self.path(p).exists()

def local_papyrus_copy(home,source):
    source=Path(source);folder=home/'.local/share/ming-papyrus/documents'/('a'*32);folder.mkdir(parents=True,mode=0o700)
    original=folder/'original.docx';working=folder/(source.stem+' · 副本.docx')
    original.write_bytes(source.read_bytes());original.chmod(0o400);working.write_bytes(source.read_bytes());working.chmod(0o600)
    (folder/'record.json').write_text(json.dumps([working.name,c.digest(source)]));return working

def fixture_windows(home,work,closed,predicate):
    wa=[b'/usr/bin/python3',b'-P',b'-B',b'-m',b'workbench',b'ui',b'']
    loa=[b'/usr/lib/libreoffice/program/soffice.bin',('-env:UserInstallation='+(home/'.local/share/ming-papyrus/office-profile').as_uri()).encode(),str(work).encode()]
    windows=[('102','20','Papyrus · 文档工作台',wa,'b'),('105','20','Papyrus · 本地办公文件',wa,'e'),('104','21',work.name+' — LibreOffice Writer',loa,'d')]
    return [{'wid':wid,'pid':pid,'identity':marker*64} for wid,pid,title,args,marker in windows if wid not in closed and predicate(title,args)]

class LocalRemaining(unittest.TestCase):
 def test_root_guest_manifest_relay_stages_and_independent_readback(self):
  # This local mock deliberately executes the QA control flow, document
  # creation helper, actual file/hash logic, report writes and UNIX datagrams.
  # No actual dpkg, mount, desktop UI, AppImage or browser is started here.
  with tempfile.TemporaryDirectory() as tmp, ExitStack() as e:
   base=Path(tmp).resolve();uid=os.getuid();home=base/'home';home.mkdir()
   for n in ('Desktop','下载','.cache'): (home/n).mkdir()
   fat=base/'fat';lab=base/'lab';helper=base/'helper';helper.mkdir();templates=base/'templates';templates.mkdir(mode=0o755)
   proc=base/'proc';proc.mkdir();ready=lab/'ready.json';archive=lab/'tiny.deb';payload=base/'sample.bin'
   cache=home/'.cache';report=cache/'ming-qa-feedback19.json';partial=cache/c.CHECKPOINT;diag=cache/'ming-qa-feedback19-client-phase'
   wire=base/'wire';sock=e.enter_context(socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM));sock.bind(str(wire));sock.settimeout(.2)
   home_dev=home.stat().st_dev;fat_dev=home_dev+11
   real_stat=Path.stat;real_mount=Path.is_mount
   def mocked_stat(path,*a,**k):
    r=real_stat(path,*a,**k)
    if path==fat or fat in path.parents:
     vals=list(r);vals[2]=fat_dev;return os.stat_result(vals)
    return r
   e.enter_context(patch.object(Path,'stat',mocked_stat))
   e.enter_context(patch.object(Path,'is_mount',lambda p:p==fat or real_mount(p)))
   installed=False;phases=[]
   def cmd(*args,**kw):
    nonlocal installed
    if args[:4]==('dpkg-deb','--root-owner-group','-Znone','--build'):
     Path(args[-1]).write_bytes(b'synthetic local harness small deb');return ''
    if args[:2]==('dpkg-deb','-f'):return c.APP
    if args[:2]==('dpkg','-i'):
     assert Path(args[-1])==archive;payload.write_bytes(c.CONTENT);installed=True;return ''
    if args[:3]==('mount','-t','vfat'):
     assert Path(args[-1])==fat and 'rw,nosuid,nodev,noexec' in args[4];return ''
    raise AssertionError(args)
   for name,value in dict(HOME=home,LAB=lab,READY=ready,FAT=str(fat),PAYLOAD=str(payload),guarded=lambda:pwd.getpwuid(uid),
         cmd=cmd,safe_device=lambda u,s,n:'/dev/vdb' if (u,s,n)==(c.FAT_UUID,'MingQAFat19',64*c.MIB) else None,
         pkgstate=lambda:'installed 1.0 amd64' if installed else 'absent',no_audit=lambda:True,
         serial_diag=lambda component,stage:phases.append((component,stage))).items():
    e.enter_context(patch.object(root,name,value))
   # create() checks the real installed payload in its final system-relative
   # path. Its dpkg mock above is the only producer of that local file.
   root.create()
   obj=json.loads(ready.read_text())
   self.assertEqual(set(obj),{'tiny_archive_sha256','tiny_archive_bytes','fat_dev','fixture_preinstalled'})
   self.assertEqual(c.load_remaining_ready(ready,home,fat,uid),obj)
   self.assertEqual(obj['fat_dev'],fat_dev)
   self.assertEqual(phases,[('setup',x) for x in ('identity','package','devices','mounts','ready')])

   # Real shipping Office create_blank helper, local minimal synthetic
   # macro-free OOXML inputs, real files/duplicate and SHA assertions.
   spec=importlib.util.spec_from_file_location('office_template',ROOT/'assets/ming-office-templates.py')
   office=importlib.util.module_from_spec(spec);spec.loader.exec_module(office)
   office.TEMPLATE_DIRECTORY=templates;office.TEMPLATE_UID=uid
   for kind,main in c.MAIN.items():
    with zipfile.ZipFile(templates/('blank.'+kind),'w') as z:
     z.writestr('[Content_Types].xml','<Types/>');z.writestr(main,'<document/>')
   current=[None]
   def mock_lines(frame):
    x,y,_,_=frame;return [(evidence.norm(evidence.TEXT[k]),(x+35,y+25+38*i,x+135,y+43+38*i)) for i,k in enumerate(evidence.FORMATS)]
   def choose(kind,points,location,action,witness):
    prefix=location+'-'+action
    for stage in ('before','menu','confirm'):screenshot(prefix+'-'+stage)
    files=[cache/('ming-qa-feedback19-'+prefix+'-'+stage+'.png') for stage in ('before','menu','confirm')]
    f=evidence.menu_frame(*files[:2]);lines=mock_lines(f)
    receipt=evidence.dual_menu_target(kind,f,lines,lines,[{'name':c.LABELS[kind],'point':[98,17]}]);self.assertTrue(receipt)
    receipt.update({stage+'_sha':c.digest(path) for stage,path in zip(('before','menu','confirm'),files)});receipt['stable']=True
    witness(receipt);office.create_blank(current[0],kind)
   create=q.create_all
   def create_in(folder,points,shot):
    current[0]=Path(folder);return create(folder,points,shot)
   def files(folder,shot):return create_in(folder,[(10,10)],shot)
   def screenshot(label):
    p=cache/('ming-qa-feedback19-'+label+'.png');im=Image.new('RGB',(1280,800),'white')
    if label.endswith(('-menu','-confirm')):ImageDraw.Draw(im).rectangle((200,200,450,450),fill='#666666')
    im.save(p);q.data['screenshots'][label]=c.digest(p);q.checkpoint()
   # Real local execution of portable harness checks. Only installer
   # executable, display and proc-shims are simulated, using isolated files.
   original=helper/'QA19 Portable.AppImage';original.write_bytes(b'only local synthetic appimage fixture')
   binary=helper/'ming-appimage-installer';binary.write_text('#!/bin/sh\nexit 0\n');binary.chmod(0o755)
   installed_path=home/'.local/share/ming-appimage/portable.AppImage';desktop_path=home/'.local/share/applications/qa.desktop'
   for p in (installed_path.parent,desktop_path.parent):p.mkdir(parents=True)
   portable_result={'ok':True,'app_id':c.digest(original),'name':'QA19 Portable','installed_file':str(installed_path),
                   'desktop_file':str(desktop_path),'run_mode':'direct'}
   def command(*a,**kw):
    if a==('xdg-user-dir','DESKTOP'):return str(home/'Desktop')
    if a==('xdg-user-dir','DOWNLOAD'):return str(home/'下载')
    if a[:2]==(str(binary),'inspect'):
     self.assertTrue(Path(a[-1]).is_file());return json.dumps({'ok':True,'sha256':c.digest(Path(a[-1])),'publisher_verified':False})
    if a[:2]==(str(binary),'install'):
     self.assertEqual(a[3],c.digest(original));installed_path.write_bytes(Path(a[-1]).read_bytes());desktop_path.write_text('[Desktop Entry]\n')
     return json.dumps(portable_result)
    if a==('xdotool','key','Escape'):return ''
    raise AssertionError(a)
   def spawn(args,**kw):
    self.assertEqual(args,['gio','launch',str(desktop_path)])
    Path(kw['env']['MING_QA_RESULT']).write_text('version1\ndirect\n')
    return N(returncode=0)

   # Real manager() state progression, mock GTK widgets/buttons deliberately
   # standing in for the real GUI. All data-path and post-removal checks are
   # actual, while no UI claim follows from this unit-level replay.
   manager_ui=['nav'];callback=[None];window=N(is_active=lambda:True,close=lambda:None)
   class Nav:
    page_name='installed'
    def activate(self):manager_ui[0]='refreshed';return True
   class Row:
    def __init__(self,title,subtitle):self.title=title;self.subtitle=subtitle
    def get_title(self):return self.title
    def get_subtitle(self):return self.subtitle
   local=Row(c.TITLE,'版本 '+c.VERSION+' 只读')
   porta=Row('QA19 Portable','本机托管文件')
   def mapped(w):
    return [Nav()] if manager_ui[0]=='nav' else [local] if manager_ui[0]=='rows' else [porta] if manager_ui[0]=='refreshed' else []
   def labels(w):
    return [c.APP,'未能从受信任的商店目录核实来源'] if manager_ui[0]=='detail' else ['Debian 软件包','AppImage']
   def button(w,title):
    valid=(w is local and title=='详情') or (w is porta and title=='管理') or (
       w is window and title in {'detail':('返回',),'back':('刷新',)}.get(manager_ui[0],()))
    return N(title=title,grab_focus=lambda:True,get_mapped=lambda:True,has_focus=lambda:True) if valid else None
   def activate_button(b):
    manager_ui[0]={'详情':'detail','返回':'back','刷新':'refreshed','管理':'portable'}[b.title]
   controls=[]
   def control(bound,label,shot):
    controls.append(label);screenshot(shot)
    if label=='移除应用':installed_path.unlink();desktop_path.unlink()
    return 'owner-atspi-gui-action'
   def package_window(_):return {'wid':'103','pid':'103','identity':'c'*64} if manager_ui[0]=='portable' else None
   def runpath(path,**kwargs):
    if path==c.STORE:
     for _ in range(30):
      if not callback[0]():return
     raise RuntimeError('mock manager loop')
    if Path(path).name=='owner_guest.py':return {'connect':lambda:object(),'focused_agent':lambda:False,'session':lambda bus:(None,False)}
    if Path(path).name=='vendor_guest.py':return {'labels':labels,'button':button,'mapped':mapped,'activate':activate_button}
    return {}
   class FakeClock:
    t=100.0
    @classmethod
    def monotonic(cls):return cls.t
    @classmethod
    def sleep(cls,n):cls.t+=n
   browse=[];work=[None]
   def open_copy(paths,ctx):
    browse.append(('papyrus',paths));work[0]=local_papyrus_copy(home,paths[0]);return True
   def appinfo(name):
    if name=='ming-browser.desktop':return N(launch_uris=lambda paths,ctx:browse.append(('browser',paths)) or True)
    if name=='papyrus-workbench.desktop':return N(launch=open_copy)
   gi=ModuleType('gi');gi.require_version=lambda *a:None;repo=ModuleType('gi.repository')
   repo.Gtk=N(ListBoxRow=Nav);repo.Adw=N(ActionRow=Row);repo.Atspi=N(init=lambda:None);repo.Gio=N(
       DesktopAppInfo=N(new=appinfo),File=N(new_for_path=lambda p:p))
   repo.GLib=N(timeout_add=lambda ms,cb:callback.__setitem__(0,cb))
   gi.repository=repo;e.enter_context(patch.dict(sys.modules,{'gi':gi,'gi.repository':repo}))
   memory={'available':500*1024**2,'total':2*1024**3,'swap_used':0,'psi_avg10':{'some':.1}}
   closed=[]
   def owned(pattern,needle):return '101' if 'Ming QA' in pattern else '102' if 'Papyrus' in pattern else '103'
   initial=dict(events=[],screenshots={},flags={},failures={},stages={})
   def real_probe(d,u):
    # Local synthetic FAT's manifest device number is injected, but this
    # write/fstat/read/remove probe is real on the actual local filesystem.
    with patch.object(Path,'stat',real_stat):return c.probe_directory_write(d,u)
   # The same validated manifest produced by root.create is consumed in main.
   # On macOS this test host isn't uid0; only this owner argument is adapted.
   opts=dict(HOME=home,CACHE=cache,REPORT=report,READY=ready,PARTIAL=partial,DIAG=diag,ROOT=str(helper),
       FAT=str(fat),TEMPLATE_ROOT=templates,TEMPLATE_OWNER=uid,APPIMAGE_INSTALLER=binary,PROC=proc,WIRE=str(wire),UID=uid,data=initial,
       identity=lambda:None,client_identity_valid=False,client_stage='identity',load_remaining_ready=lambda p,hh,f,u:c.load_remaining_ready(p,hh,f,uid),
       pkgstate=lambda:'installed 1.0 amd64',no_audit=lambda:True,ready=lambda:None,mem=lambda:memory,
       choose_context=choose,create_all=create_in,files=files,screen=screenshot,command=command,probe_directory_write=lambda d,u:real_probe(d,u),
       main_window=lambda:window,manager_control=control,management_context=lambda b,p:'owner-atspi',scroll_management_row=lambda w,r,b:{'visible':True,'row':[0,30,300,80],'button':[200,40,60,30],'page':500,'scroll':100,'selected_name':'QA19 Portable'},package_window=package_window,package_process_count=lambda x:1,active_window=lambda:'103',owned_window=owned,live_owned_windows=lambda pred:fixture_windows(home,work[0],closed,pred),window_identity=lambda wid,needle:('a' if wid=='101' else 'b')*64,wm_close=lambda wid:closed.append(wid),
       wait=lambda fn,limit=18:fn() or (_ for _ in ()).throw(TimeoutError()),
       rects=lambda label:[],content_visible=lambda wid,phrase:wid in ('101','102','104','105'),activate=lambda wid:5,
       time=FakeClock)
   for name,value in opts.items():e.enter_context(patch.object(q,name,value))
   e.enter_context(patch.dict(os.environ,{'XDG_DATA_HOME':str(home/'.local/share')}));e.enter_context(patch.object(q.runpy,'run_path',runpath));e.enter_context(patch.object(q.subprocess,'run',spawn))
   e.enter_context(patch.object(q.os,'_exit',side_effect=SystemExit(0)))
   # Same actual stage/receipt sequencing and datagram emitter.
   with self.assertRaises(SystemExit):q.main()
   sent=[sock.recv(64).decode() for _ in c.EVENTS];self.assertEqual(sent,list(c.EVENTS))
   actual=json.loads(report.read_text());self.assertEqual(actual['stages'],dict.fromkeys(c.REMAIN_STAGES,'passed'),str({k:v for k,v in actual.items() if k in ('failures','manager_stage','manager_error_class','portable')}))
   self.assertEqual(json.loads(partial.read_text()),actual);self.assertEqual(actual['failures'],{})
   self.assertEqual(actual['portable']['download_method'],'xdg');self.assertEqual(actual['portable']['download_relative'],'下载/QA19 Portable.AppImage');self.assertTrue(actual['portable']['user_config_preserved']);self.assertFalse(installed_path.exists());self.assertFalse(desktop_path.exists())
   self.assertEqual(actual['workload']['duration_s'],60);self.assertGreaterEqual(actual['workload']['elapsed_ms'],60000);self.assertGreaterEqual(len(actual['workload']['ram']),8)
   self.assertEqual(set(actual['office_progress']),{'fat'});self.assertTrue(actual['office_progress']['fat']['write_probe']);self.assertTrue(actual['office_progress']['fat']['observed_files']['files'])
   self.assertTrue(actual['portable']['setup_only']);self.assertFalse(actual['portable']['launch_repeated']);self.assertFalse((cache/'ming-qa-remaining-launch.txt').exists());self.assertNotIn('local_deb_inventory_readonly',actual['flags'])
   self.assertEqual(len(browse),2);self.assertEqual(set(closed),{'101','102','103','104','105'})
   self.assertTrue(all(c.client_diagnostics(diag.read_bytes())[i]['result']=='ok' for i in range(7)))

   # Independently run the actual host readback validators over all synthetic
   # on-disk data, including Office files, original/marker and retained config.
   status=base/'dpkg-status';status.write_text('Package: '+c.APP+'\nStatus: install ok installed\nArchitecture: amd64\n\n')
   g=FakeGS(status)
   @contextmanager
   def appliance(*a,**kw):yield g,{}
   artifact=base/'artifact';artifact.mkdir();vm=N(original={'verified':'fixture'},report={'events':sent,'synthetic_appimage_sha256':c.digest(original)},report_path=artifact/'report.json')
   # Real synthetic files from the actual helper; simulate only the machine's
   # two post-shutdown FAT decoder receipts in this local harness.
   fat_entries={p.name:{'bytes':p.stat().st_size,'sha256':c.digest(p),'regular':True} for p in (fat/'qa-office').iterdir()}
   (lab/'fat-teardown.json').write_text(json.dumps({'uuid':c.FAT_UUID,'serial':'MingQAFat19','bytes':64*c.MIB,'stage':'complete','synced':True,'unmounted':True,'device_number':fat_dev,'files':{n:{**r,'device':fat_dev} for n,r in fat_entries.items()}}))
   vm.report['fat_raw_diagnostics']={'raw_bytes':64*c.MIB,'retained':'fat-disposable.raw','raw_sha256':'e'*64,'immutable_after':True,'default':{'entries':{}},'utf8':{'directory_present':True,'entries':json.loads(json.dumps(fat_entries))},'mtools':{'status':'read-only','actual_names':list(fat_entries),'entries':json.loads(json.dumps(fat_entries))}}
   for name,value in dict(HOME=home,REPORT_IN=report,PARTIAL=partial,CLIENT_DIAG=diag,OUT=str(lab),PAYLOAD=str(payload),
          verify_product=lambda gg:vm.original,appliance=appliance,TEMPLATE_ROOT=str(templates),TEMPLATE_OWNER=uid,
          raw_fat_inventory=lambda vv,rows=None:(h.verify_office(g,fat/'qa-office',rows) if rows is not None else h.read_office_inventory(g,fat/'qa-office'))).items():
    e.enter_context(patch.object(h,name,value))
   e.enter_context(patch.object(h.visual,'menu_ocr',lambda image,frame,run:(mock_lines(frame),mock_lines(frame))))
   h.readback(vm,True)
   self.assertTrue(vm.report['passed'],vm.report)
   self.assertTrue(all(vm.report['readback'][x] for x in c.REMAIN_STAGES));self.assertTrue(vm.report['readback']['tiny_deb']);self.assertTrue(vm.report['readback']['office_templates'])
   self.assertTrue(vm.report['portable_source_partial']);self.assertEqual(vm.report['workload_originals_partial'],{'docx':True,'page':True})
   # Corrupt one duplicate after the guest: host must independently reject it
   # and still preserve unrelated passed-stage readbacks instead of returning.
   self.assertTrue(vm.report['fat_two_decoder_verified']);self.assertTrue(vm.report['fat_default_translation_differed'])
   bad='新建文档 (2).docx';(fat/'qa-office'/bad).write_bytes(b'corrupt');vm.report['fat_raw_diagnostics']['mtools']['entries'][bad]['sha256']=c.digest(fat/'qa-office'/bad)
   h.readback(vm,True);self.assertFalse(vm.report['passed']);self.assertFalse(vm.report['readback']['fat'])
   self.assertTrue(vm.report['readback']['workload']);self.assertIn('fat',vm.report['readback_errors'])
   (cache/'ming-qa-feedback19-portable-manager.png').write_bytes(b'corrupt screenshot')
   h.readback(vm,True);self.assertFalse(vm.report['passed']);self.assertFalse(vm.report['readback']['manager'])
   self.assertIn('screenshot-portable-manager',vm.report['readback_errors']);self.assertTrue(vm.report['readback']['workload'])

 def test_actual_qa22_right_click_timeout_retains_selected_menu_and_disk_snapshot(self):
  with tempfile.TemporaryDirectory() as tmp, ExitStack() as e:
   base=Path(tmp).resolve();uid=os.getuid();target=base/'desktop';target.mkdir();t=base/'templates';t.mkdir()
   for kind,main in c.MAIN.items():
    with zipfile.ZipFile(t/('blank.'+kind),'w') as z:
     z.writestr('[Content_Types].xml','ok');z.writestr(main,'macro-free')
   initial=dict(events=['session'],screenshots={},flags={},failures={},stages={})
   def screen(label):
    p=base/(label+'.png');Image.new('RGB',(1280,800),'white').save(p)
    q.data['screenshots'][label]=c.digest(p);q.checkpoint()
   def choose(kind,points,location,action,witness):
    self.assertEqual(kind,'docx');screen('desktop-docx-menu');witness({'method':'synthetic','point':[100,100]})
    # Deliberately do not create a file after mock click.
   def timeout(*a):raise TimeoutError()
   for name,value in dict(data=initial,PARTIAL=base/'partial.json',UID=uid,TEMPLATE_ROOT=t,TEMPLATE_OWNER=uid,
        choose_context=choose,screen=screen,wait=timeout).items():e.enter_context(patch.object(q,name,value))
   with self.assertRaises(TimeoutError):q.create_all(target,[(100,100)],'desktop-office')
   saved=json.loads((base/'partial.json').read_text());row=saved['office_progress']['desktop']
   self.assertEqual(row['failure_class'],'TimeoutError');self.assertEqual(row['failure_phase'],'clicked')
   self.assertTrue(row['write_probe']);self.assertEqual(row['observed_files']['files'],{})
   self.assertTrue({'desktop-docx-menu','desktop-docx-postclick','desktop-docx-failure'}<=set(saved['screenshots']))

 def test_qa22_workload_first_sample_failure_identifies_phase(self):
  with tempfile.TemporaryDirectory() as tmp, ExitStack() as e:
   base=Path(tmp).resolve();home=base/'home';home.mkdir();uid=os.getuid()
   initial=dict(events=list(c.EVENTS[:c.EVENTS.index('workload')]),screenshots={},flags={},failures={},stages={})
   class Clock:
    t=100.0
    @classmethod
    def monotonic(cls):return cls.t
    @classmethod
    def sleep(cls,n):cls.t+=n
   work=[None];writer_activations=[0]
   def act(wid):
    if wid=='104':
     writer_activations[0]+=1
     if writer_activations[0]>=2:raise RuntimeError('synthetic activation rejected')
    return 5
   def open_copy(paths,ctx):work[0]=local_papyrus_copy(home,paths[0]);return True
   gio=N(DesktopAppInfo=N(new=lambda n:N(launch_uris=lambda *a:True,launch=open_copy)),File=N(new_for_path=lambda p:p))
   opts=dict(data=initial,PARTIAL=base/'partial.json',HOME=home,UID=uid,ready=lambda:None,time=Clock,mem=lambda:{'available':500,'total':2000,'swap_used':0,'psi_avg10':{}},
             owned_window=lambda pattern,needle:'101' if 'Ming QA' in pattern else '102',
             live_owned_windows=lambda pred:fixture_windows(home,work[0],[],pred),window_identity=lambda wid,n:('a' if wid=='101' else 'b')*64,
             wait=lambda f,limit=18:f() or (_ for _ in ()).throw(TimeoutError()),observe_content=lambda *a:'atspi',rects=lambda label:[],
             activate=act,screen=lambda label:None,send=lambda event:None,command=lambda *a:'')
   for name,value in opts.items():e.enter_context(patch.object(q,name,value))
   e.enter_context(patch.dict(os.environ,{'XDG_DATA_HOME':str(home/'.local/share')}));e.enter_context(patch.object(q,'Gio',gio,create=True))
   e.enter_context(patch.object(q,'owner',{'focused_agent':lambda:False},create=True))
   q.execute_stage('workload',q.workload)
   r=json.loads((base/'partial.json').read_text())
   self.assertEqual(r['stages']['workload'],'failed')
   self.assertEqual(r['workload_progress'],'sample-activate-papyrus')
   self.assertEqual(r['workload_steps']['failure_class'],'RuntimeError')
   self.assertNotIn('workload_partial',r)
   self.assertTrue((home/'QA19-本地办公/合成中文工作稿.docx').is_file())
   self.assertTrue((home/'QA19-本地办公/合成网页.html').is_file())

 def test_actual_guest_stage_error_receipt_and_next_stage(self):
  with tempfile.TemporaryDirectory() as tmp, ExitStack() as e:
   base=Path(tmp).resolve();uid=os.getuid();partial=base/'partial.json'
   initial=dict(events=['session'],screenshots={},flags={},failures={},stages={});wire=base/'wire'
   sock=e.enter_context(socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM));sock.bind(str(wire));sock.settimeout(.2)
   for name,value in dict(data=initial,PARTIAL=partial,UID=uid,WIRE=str(wire),command=lambda *a:'').items():
    e.enter_context(patch.object(q,name,value))
   e.enter_context(patch.object(q,'owner',{'focused_agent':lambda:False},create=True))
   def fail():
    self.assertEqual(json.loads(partial.read_text())['stages']['fat'],'running')
    raise FileNotFoundError('synthetic')
   q.execute_stage('fat',fail)
   self.assertEqual(sock.recv(64),b'fat')
   self.assertEqual(json.loads(partial.read_text())['stages']['fat'],'failed')
   self.assertEqual(json.loads(partial.read_text())['failures']['fat'],'FileNotFoundError')
   def good():self.assertEqual(json.loads(partial.read_text())['stages']['portable'],'running')
   q.execute_stage('portable',good);self.assertEqual(sock.recv(64),b'portable')
   self.assertEqual(json.loads(partial.read_text())['stages'],{'fat':'failed','portable':'passed'})

if __name__=='__main__':unittest.main()
