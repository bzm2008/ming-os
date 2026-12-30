"""Exact-source QA contracts; real candidate22 screen fixture, simulated AT-SPI."""
import copy,hashlib,json,os,sys,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch
from PIL import Image,ImageDraw
ROOT=Path(__file__).resolve().parents[1]/'tools/qa/dot-feedback19'
sys.path.insert(0,str(ROOT))
import case as c
import guest
import ui_evidence as v

OWNER='d'*64
FRAME=[359,88,921,636]
ROW_RECTS=[[379,418,901,460],[379,470,901,512],[379,522,901,564],[379,574,901,616]]
EXPECTED=v.MANAGER_LAYOUTS[0]

def actual(frame=FRAME):
    fixture=ROOT/'fixtures/actual22-manager-frame.png'
    assert hashlib.sha256(fixture.read_bytes()).hexdigest()=='d641b76a44e554a84fb6a36e3e00841335e32ec585ac5c69ad901d833c666a43'
    im=Image.new('L',(1280,800),127);im.paste(Image.open(fixture).convert('L'),tuple(frame[:2]));return im

def semantic(layout=EXPECTED,rects=ROW_RECTS,frame=FRAME,local=True):
    out=[]
    for name,(x,y,r,b) in zip(layout,rects):
        win=[x-frame[0],y-frame[1],r-x,b-y]
        out.append({'name':name,'owner':OWNER,'visible':True,'enabled':True,'screen_rect':win if local else [x,y,r-x,b-y],'window_rect':win})
    return out

class Manager(unittest.TestCase):
    def test_actual_frame_shape_and_both_coordinate_systems(self):
        im=actual()
        self.assertEqual(v.manager_button_regions(im,FRAME),ROW_RECTS)
        for local in (True,False):
            rows=semantic(local=local)
            r=v.manager_button_target(im,FRAME,'卸载…',OWNER,rows)
            self.assertEqual(r['point'],[640,543]);self.assertEqual(r['regions'],ROW_RECTS)
            self.assertTrue(v.stable_manager_button(im,im,r,r))
    def test_window_movement_is_not_stale_click(self):
        new=[FRAME[0]+27,FRAME[1]+38,FRAME[2]+27,FRAME[3]+38]
        moved=[[a+27,b+38,c+27,d+38] for a,b,c,d in ROW_RECTS]
        a=v.manager_button_target(actual(),FRAME,'卸载…',OWNER,semantic())
        b=v.manager_button_target(actual(new),new,'卸载…',OWNER,semantic(rects=moved,frame=new))
        self.assertEqual(b['point'],[667,581])
        self.assertFalse(v.stable_manager_button(actual(),actual(new),a,b))
        self.assertIsNone(v.manager_button_target(actual(new),FRAME,'卸载…',OWNER,semantic()))
    def test_hidden_wrong_owner_duplicate_swapped_buttons_rejected(self):
        im=actual()
        for change in ('hide','disable','wrong-owner','duplicate','wrong-label','swapped','stale','missing'):
            rows=semantic()
            if change=='hide':rows[2]['visible']=False
            if change=='disable':rows[2]['enabled']=False
            if change=='wrong-owner':rows[2]['owner']='e'*64
            if change=='duplicate':rows.append(copy.deepcopy(rows[2]))
            if change=='wrong-label':rows[2]['name']='卸货…'
            if change=='swapped':
                rows[1]['screen_rect'],rows[2]['screen_rect']=rows[2]['screen_rect'],rows[1]['screen_rect']
                rows[1]['window_rect'],rows[2]['window_rect']=rows[2]['window_rect'],rows[1]['window_rect']
            if change=='stale':rows[2]['screen_rect']=[100,100,522,42];rows[2]['window_rect']=[100,100,522,42]
            if change=='missing':rows.pop(2)
            with self.subTest(change=change):self.assertIsNone(v.manager_button_target(im,FRAME,'卸载…',OWNER,rows))
        self.assertIsNone(v.manager_button_target(im,FRAME,'卸载…','e'*64,semantic()))
    def test_actual_button_changed_or_obscured_blocks(self):
        im=actual();q=v.manager_button_target(im,FRAME,'卸载…',OWNER,semantic())
        changed=im.copy();ImageDraw.Draw(changed).rectangle((620,535,663,550),fill=50)
        self.assertFalse(v.stable_manager_button(im,changed,q,q))
        ImageDraw.Draw(changed).rectangle((379,522,901,564),fill=245)
        self.assertIsNone(v.manager_button_target(changed,FRAME,'卸载…',OWNER,semantic()))
    def test_synthetic_confirmation_has_two_proven_buttons(self):
        # Confirmation pixels are synthetic; real new candidate must obtain
        # fresh actual screenshots, full semantic layout and owner.
        im=Image.new('L',(1280,800),127);screen=ImageDraw.Draw(im)
        screen.rectangle(FRAME,fill=245)
        rs=[[379,522,901,564],[379,574,901,616]]
        for r in rs:
            screen.rounded_rectangle(r,radius=14,fill=225)
            x=(r[0]+r[2])//2;y=(r[1]+r[3])//2
            screen.rectangle((x-18,y-7,x+18,y+7),fill=50)
        rows=semantic(v.MANAGER_LAYOUTS[1],rs)
        for label,n in (('取消',1),('移除应用',0)):
            q=v.manager_button_target(im,FRAME,label,OWNER,rows)
            self.assertEqual(q['point'],[(rs[n][0]+rs[n][2])//2,(rs[n][1]+rs[n][3])//2])
    def test_xwininfo_absolute_bounds_reject_hidden_wrong_size(self):
        raw='  Absolute upper-left X:  359\n  Absolute upper-left Y:  88\n  Width: 562\n  Height: 548\n  Map State: IsViewable\n'
        self.assertEqual(v.managed_frame_from_xwininfo(raw),FRAME)
        for text in (raw.replace('IsViewable','IsUnMapped'),raw.replace('562','2000'),raw.replace('Absolute upper-left','Relative upper-left'),raw+'  Width: 562\n'):
            self.assertIsNone(v.managed_frame_from_xwininfo(text))
    def test_nested_label_exact_button_semantic_and_process_scope(self):
        class State:
            def __init__(self,values):self.values=values
            def contains(self,v):return v in self.values
        class Node:
            def __init__(self,role,name='',children=(),pid=120,rect=None,states=('show','visible','enabled','sensitive')):
                self.role=role;self.name=name;self.children=list(children);self.pid=pid;self.rect=rect;self.states=states
            def get_role(self):return self.role
            def get_name(self):return self.name
            def get_process_id(self):return self.pid
            def get_child_count(self):return len(self.children)
            def get_child_at_index(self,i):return self.children[i]
            def get_state_set(self):return State(self.states)
            def get_text_iface(self):return None
            def get_component_iface(self):return self
            def get_extents(self,coord):return NS(x=self.rect[0],y=self.rect[1],width=self.rect[2],height=self.rect[3])
        buttons=[Node('button',children=[Node('label',r['name'])],rect=r['window_rect']) for r in semantic()]
        win=Node('frame','软件安装',buttons)
        wrong=Node('app',pid=999,children=[Node('frame','软件安装',buttons,pid=999)])
        app=Node('app',children=[win]);desktop=Node('desktop',children=[wrong,app])
        atspi=NS(get_desktop=lambda _:desktop,Role=NS(PASSWORD_TEXT='password',FRAME='frame',WINDOW='window',PUSH_BUTTON='button',LABEL='label'),
                  StateType=NS(SHOWING='show',VISIBLE='visible',ENABLED='enabled',SENSITIVE='sensitive'),CoordType=NS(SCREEN=0,WINDOW=1))
        with patch.object(guest,'Atspi',atspi,create=True),patch.object(guest,'GLib',NS(Error=ValueError),create=True):
            got=guest.management_semantic_buttons({'pid':'120','identity':OWNER},'卸载…')
            self.assertEqual(got,sorted(semantic(),key=lambda x:x['name']))
            buttons[2].children[0].states=()
            self.assertIsNone(v.manager_button_target(actual(),FRAME,'卸载…',OWNER,guest.management_semantic_buttons({'pid':'120','identity':OWNER},'卸载…')))
            buttons[2].children[0].states=('show','visible')
            buttons[2].children[0].pid=999
            self.assertIsNone(v.manager_button_target(actual(),FRAME,'卸载…',OWNER,guest.management_semantic_buttons({'pid':'120','identity':OWNER},'卸载…')))
            buttons[2].children[0].pid=120
            app.children.append(Node('frame','软件安装',buttons))
            self.assertEqual(guest.management_semantic_buttons({'pid':'120','identity':OWNER},'卸载…'),[])

class Papyrus(unittest.TestCase):
    def test_exact_private_mode_and_durable_copy_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            home=Path(tmp).resolve();root=home/'.local/share/ming-papyrus/documents';root.mkdir(parents=True,mode=0o700)
            folder=root/('a'*32);folder.mkdir(mode=0o700)
            src=home/'合成中文工作稿.docx';data=b'test synthetic only';src.write_bytes(data)
            h=hashlib.sha256(data).hexdigest();work=folder/(src.stem+' · 副本.docx');backup=folder/'original.docx';record=folder/'record.json'
            work.write_bytes(data);work.chmod(0o600);backup.write_bytes(data);backup.chmod(0o400)
            record.write_text(json.dumps([work.name,h]));record.chmod(0o600)
            q=v.papyrus_copy_record(home,root,set(),src,h,os.getuid())
            self.assertEqual(q['record_mode'],0o600);self.assertTrue(q['distinct_inodes'])
            for mode in (0o644,0o664,0o400):
                record.chmod(mode);self.assertIsNone(v.papyrus_copy_record(home,root,set(),src,h,os.getuid()))
            record.chmod(0o600);folder.chmod(0o750);self.assertIsNone(v.papyrus_copy_record(home,root,set(),src,h,os.getuid()))
            folder.chmod(0o700);record.unlink();record.symlink_to(src);self.assertIsNone(v.papyrus_copy_record(home,root,set(),src,h,os.getuid()))
            self.assertEqual(src.read_bytes(),data);self.assertEqual(backup.read_bytes(),data);self.assertEqual(work.read_bytes(),data)
    def test_no_fat_manifest_and_data_protocol(self):
        self.assertEqual(c.EVENTS,('session','portable','manager','workload','done'))
        m={'tiny_archive_sha256':'a'*64,'tiny_archive_bytes':100,'fixture_preinstalled':True}
        self.assertEqual(c.remaining_manifest(m),m)
        with self.assertRaises(RuntimeError):c.remaining_manifest(dict(m,fat_dev=65040))
        with tempfile.TemporaryDirectory() as tmp:
            home=Path(tmp).resolve();p=home/'ready.json';p.write_text(json.dumps(m));p.chmod(0o644)
            self.assertEqual(c.load_remaining_ready(p,home,os.getuid()),m)
            p.unlink();p.symlink_to(home/'missing')
            with self.assertRaises(RuntimeError):c.load_remaining_ready(p,home,os.getuid())
        s={}
        for stage in c.REMAIN_STAGES:c.stage_receipt(s,stage,'running');c.stage_receipt(s,stage,'passed')
        self.assertEqual(set(s),{'portable','manager','workload'})
    def test_exact_pin_fails_closed_before_inventory(self):
        if c.ISO_BYTES==0:
            with self.assertRaises(RuntimeError):c.pin(f'{c.RUN} {c.SOURCE} {c.ISO_SHA} {c.ISO_BYTES}')
        else:
            pin=f'{c.RUN} {c.SOURCE} {c.ISO_SHA} {c.ISO_BYTES}'
            self.assertEqual(c.pin(pin),(c.RUN,c.SOURCE,c.ISO_SHA,str(c.ISO_BYTES)))
            with self.assertRaises(RuntimeError):c.pin(pin.replace(c.ISO_SHA,'f'*64))

if __name__=='__main__':unittest.main()
