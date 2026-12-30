"""The strict visible query gate never equates desktop OCR with a launch."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from PIL import Image

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools/vm27'))
import app_checks as target

class VM:
    def __init__(self,folder):
        self.out=Path(folder);self.keys=[];self.frames=[]
        self.size=(1280,800)
    def key(self,key):self.keys.append(key)
    def click(self,x,y):self.keys.append(('click',x,y))
    def wait(self,name,*_):self.keys.append(('wait',name))
    def capture(self,name):
        self.frames.append(name)
        path=self.out/(name+'.png')
        Image.new('RGB',(1280,800),'white').save(path)
        return path

class MonitorPreflight(unittest.TestCase):
    def test_exact_current_selection(self):
        image=Image.new('RGB',(1280,800),'white')
        valid={target.HEADER:'智能搜索本机检索',target.QUERY:'mingmonitor',target.RESULT:'铭察·任务管理器'}
        def check(values, count=10000):
            return target.monitor_match_frame(image,lambda im,box,**kw:values[box],lambda im:count)
        self.assertEqual(check(valid),'ready')
        self.assertEqual(check({**valid,target.HEADER:'我的存储应用商店'}),'search-not-visible')
        self.assertEqual(check({**valid,target.QUERY:'mingcare'}),'query-not-exact')
        self.assertEqual(check({**valid,target.RESULT:'铭卫电脑管家'}),'different-result')
        self.assertEqual(check(valid,0),'result-not-selected')
        for val in ('铭察。任务管理器','铭察 · 任务管理器','铭察任务管理器'):
            self.assertEqual(check({**valid,target.RESULT:val}),'ready')
        for val in ('铭察其他任务管理器','任务管理器·铭察','铭察·任务管理器应用','铭。察任务管理器','铭卫。电脑管家','铭察…任务管理器'):
            self.assertEqual(check({**valid,target.RESULT:val}),'different-result')
        for val in ('mingmonito','mingmonitorx','ming-monitor','mingmonitor!'):
            self.assertEqual(check({**valid,target.QUERY:val}),'query-not-exact')
        self.assertEqual(target.monitor_match_frame(Image.new('RGB',(800,600),'white')), 'geometry')

    def test_actual_monitor_window_text_not_search(self):
        self.assertTrue(target.monitor_window_text_ok('铭察全部进程进程名称资源趋势'))
        self.assertFalse(target.monitor_window_text_ok('智能搜索本机检索资源趋势'))
        self.assertFalse(target.monitor_window_text_ok('我的存储应用商店'))
        self.assertFalse(target.monitor_window_text_ok('快速体检电脑体检铭卫'))

    def test_only_independent_long_caret_is_removed(self):
        from PIL import ImageDraw,ImageChops
        image=Image.new('RGB',(1280,800),'white'); draw=ImageDraw.Draw(image)
        draw.rectangle((359,172,365,184),fill='black')  # ordinary glyph
        draw.rectangle((461,175,462,184),fill='black')
        draw.rectangle((464,165,465,189),fill='black')  # 2x25 caret
        before=image.tobytes(); cleaned=target.monitor_query_without_caret(image)
        self.assertEqual(image.tobytes(),before)
        diff=ImageChops.difference(image,cleaned).getbbox()
        self.assertEqual(diff,(464,165,466,190))
        self.assertEqual(cleaned.getpixel((461,180)),(0,0,0))
        self.assertEqual(target.QUERY,(353,157,820,200))
        # An ordinary glyph adjacent to a tall mark is not rewritten.
        draw.rectangle((463,175,463,184),fill='black')
        self.assertEqual(target.monitor_query_without_caret(image).tobytes(),image.tobytes())

    def test_surface_disappears(self):
        a=Image.new('RGB',(1280,800),'white')
        b=a.copy();b.paste('black',(320,120,950,350))
        self.assertFalse(target.monitor_same_surface(a,b))
        b=a.copy();b.paste('black',(500,180,501,197))
        self.assertTrue(target.monitor_same_surface(a,b))

    def test_trace_stops_at_first_surface_loss(self):
        with tempfile.TemporaryDirectory() as folder:
            vm=VM(folder)
            headers=iter((True,True,False))
            rows=target.monitor_input_trace(vm,1,header_same=lambda a,b:next(headers))
            self.assertEqual(vm.keys,['ctrl+a','m','i'])
            self.assertEqual([row['stage'] for row in rows],['before','select','key-01','key-02'])
            self.assertFalse(rows[-1]['same_header'])
            self.assertNotIn('ret',vm.keys)
            self.assertNotIn('alt+f4',vm.keys)

    def test_retry_no_direct_launch_or_enter_on_absent(self):
        with tempfile.TemporaryDirectory() as folder:
            vm=VM(folder)
            with patch.object(target.time,'sleep'):
                ok,rows=target.monitor_preflight(vm,'shortcut',check=lambda im:'search-not-visible',stable=lambda a,b:True,trace=lambda vm,n:([]))
            self.assertFalse(ok)
            self.assertEqual([r['state'] for r in rows],['search-not-visible','search-not-visible'])
            self.assertEqual(vm.keys.count('meta_l+spc'),1)
            self.assertNotIn('ret',vm.keys)
            self.assertEqual(vm.frames,['match-monitor','match-monitor-retry'])

    def test_no_extra_retry_if_open_shortcut_already_retried(self):
        with tempfile.TemporaryDirectory() as folder:
            vm=VM(folder)
            with patch.object(target.time,'sleep'):
                ok,rows=target.monitor_preflight(vm,'shortcut',check=lambda im:'different-result',
                                                 stable=lambda a,b:True,max_attempts=1,trace=lambda vm,n:[])
            self.assertFalse(ok)
            self.assertEqual(len(rows),1)
            self.assertNotIn('meta_l+spc',vm.keys)
            self.assertNotIn('ret',vm.keys)

    def test_first_failure_then_verified_query(self):
        with tempfile.TemporaryDirectory() as folder:
            vm=VM(folder);states=iter(('query-not-exact','ready'))
            with patch.object(target.time,'sleep'):
                ok,rows=target.monitor_preflight(vm,'shortcut',check=lambda im:next(states),stable=lambda a,b:True,trace=lambda vm,n:[])
            self.assertTrue(ok)
            self.assertEqual([r['state'] for r in rows],['query-not-exact','ready'])
            self.assertIn('confirm_sha256',rows[1])
            self.assertNotIn('ret',vm.keys)
            self.assertIn('match-monitor',vm.frames)
            self.assertIn('match-monitor-retry-confirmed',vm.frames)

if __name__=='__main__':unittest.main()
