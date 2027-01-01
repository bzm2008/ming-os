import importlib.util
from pathlib import Path
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]
SPEC=importlib.util.spec_from_file_location('ming_printer_status',ROOT/'assets/ming-printer-status.py')
STATUS=importlib.util.module_from_spec(SPEC)


class PrintStatusTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        self.assertTrue(SPEC.origin and Path(SPEC.origin).is_file(),'read-only printer probe is missing')
        SPEC.loader.exec_module(STATUS)

    def device(self,name,manufacturer='Canon',product='PIXMA Test',vid='04a9',pid='abcd',protocols=('02',)):
        dev=self.root/name; dev.mkdir()
        for key,value in dict(idVendor=vid,idProduct=pid,manufacturer=manufacturer,product=product,serial='PRIVATE-SERIAL').items():
            (dev/key).write_text(value+'\n')
        for i,protocol in enumerate(protocols):
            interface=self.root/f'{name}:1.{i}';interface.mkdir()
            for field,value in dict(bInterfaceClass='07',bInterfaceSubClass='01',bInterfaceProtocol=protocol).items():
                (interface/field).write_text(value+'\n')
        return dev

    def test_multi_interface_printer_hotplug_and_nonprinter(self):
        self.assertEqual(STATUS.scan_usb(self.root),[])
        self.device('1-2',protocols=('02','04'))
        self.device('1-3',manufacturer='Wireless',product='Wireless adapter')
        (self.root/'1-3:1.0'/'bInterfaceClass').write_text('ff\n')
        result=STATUS.scan_usb(self.root)
        self.assertEqual(len(result),1)
        self.assertEqual(result[0]['id'],'04a9:abcd')
        self.assertEqual(result[0]['protocols'],['02','04'])
        self.assertTrue(result[0]['ipp_usb'])
        self.assertNotIn('PRIVATE-SERIAL',str(result))
        for child in self.root.glob('1-2:1.*'):
            for f in child.iterdir():f.unlink()
            child.rmdir()
        self.assertEqual(STATUS.scan_usb(self.root),[])

    def test_unknown_usb_protocol_and_control_text_never_misclassified(self):
        self.device('2-1',manufacturer='A\x00\x1b',product='Unverified\nModel',protocols=('00',))
        self.device('2-2',vid='wrong')
        self.device('2-3',protocols=('02',))
        (self.root/'2-3:1.0'/'bInterfaceSubClass').write_text('02\n')
        result=STATUS.scan_usb(self.root)
        self.assertEqual(len(result),1)
        self.assertFalse(result[0]['ipp_usb'])
        self.assertNotIn('\x00',result[0]['manufacturer'])
        self.assertNotIn('\n',result[0]['product'])
        self.assertNotIn('PRIVATE-SERIAL',str(result))

    def test_explain_no_device_unmatched_and_ipp_are_distinct(self):
        usb=STATUS.scan_usb(self.root)
        self.assertIn('未发现',STATUS.describe({'usb':usb,'cups':{'state':'ready','queues':0}}))
        self.device('1-2',protocols=('02','04'))
        usb=STATUS.scan_usb(self.root)
        usb[0]['driver_match']='unmatched'
        report=STATUS.describe({'usb':usb,'cups':{'state':'ready','queues':1}})
        for phrase in ('04a9:abcd','IPP-over-USB','未确认精确驱动','佳能'):
            self.assertIn(phrase,report)
        self.assertNotIn('已适配',report)
        unavailable=STATUS.describe({'usb':usb,'cups':{'state':'unavailable'}})
        self.assertIn('无法读取',unavailable)

    def test_frozen_default_is_unchanged_and_candidate_adds_small_official_routes(self):
        packages=(ROOT/'tools/iso27/packages').read_text().split()
        for package in ('ipp-usb','system-config-printer-udev','avahi-daemon','avahi-utils','cups-pk-helper',
                        'printer-driver-gutenprint','printer-driver-brlaser','printer-driver-escpr'):
            self.assertIn(package,packages)
        self.assertNotIn('cups-browsed',packages)
        self.assertNotIn('printer-driver-hpcups',packages)
        config=(ROOT/'tools/iso27/printer-profile').read_text()
        self.assertIn('loopback',config)
        self.assertNotIn('cups-browsed.service start',config)
        for path in ('assets/ming-settings.py','apps/ming-tools/ui.py','tools/iso27/configure','tools/iso27/package-check'):
            self.assertIn('ming-printer-status',(ROOT/path).read_text(),path)

if __name__=='__main__':unittest.main()
