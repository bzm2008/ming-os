from importlib.util import spec_from_file_location,module_from_spec
from pathlib import Path
from io import BytesIO
import unittest
import zipfile
P=Path(__file__).resolve().parents[1]/'tools/qa/dot-feedback19/case.py'
spec=spec_from_file_location('dot_case',P); m=module_from_spec(spec);spec.loader.exec_module(m)
class Feedback19(unittest.TestCase):
    def test_image_identity(self):
        row=m.RUN+' '+m.SOURCE+' '+'e'*64+' 1882224640'
        self.assertEqual(m.pin(row)[0],m.RUN)
        for bad in (row.replace(m.SOURCE,'f'*40),row.replace(m.RUN,'123456789'),row+'\nmore',row.replace('1882224640','10')):
            with self.assertRaises(RuntimeError):m.pin(bad)
    def test_office_format(self):
        for kind,main in m.MAIN.items():
            buf=BytesIO()
            with zipfile.ZipFile(buf,'w') as z:
                z.writestr('[Content_Types].xml','test')
                z.writestr(main,'test')
            self.assertRegex(m.office(buf.getvalue(),kind),m.SHA)
            other=next(k for k in m.MAIN if k!=kind)
            with self.assertRaises(RuntimeError):m.office(buf.getvalue(),other)
            with zipfile.ZipFile(buf,'a') as z:z.writestr('vbaProject.bin','unexpected')
            with self.assertRaises(RuntimeError):m.office(buf.getvalue(),kind)
    def test_real_stage_necessary(self):
        good=dict(path_kind='approved-data',max_bytes=m.ARCHIVE,mount_id=35,device=1040,mode=0o600,clean=True,
                  caps={'cache':20*m.MIB,'tmp':20*m.MIB,'data':512*m.MIB},fixture_sha256='e'*64)
        self.assertEqual(m.bounded_progress(good),good)
        for change in ({'path_kind':'cache'},{'max_bytes':1024},{'clean':False},{'mode':0o644},{'caps':{**good['caps'],'data':1024}}):
            with self.assertRaises(RuntimeError):m.bounded_progress({**good,**change})
    def test_mem_metrics(self):
        row='MemTotal: 2048000 kB\nMemAvailable: 500000 kB\nSwapTotal: 1000 kB\nSwapFree: 900 kB'
        self.assertEqual(m.read_mem(row,'some avg10=0.01 avg60=0.00')['swap_used'],102400)
        with self.assertRaises(RuntimeError):m.read_mem(row.replace('500000','2050000'))
if __name__=='__main__':unittest.main()
