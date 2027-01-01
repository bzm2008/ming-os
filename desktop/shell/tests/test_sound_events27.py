"""Pure fixtures for physical identity, mount evidence and optional sound routing."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest.mock import Mock
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ming_shell import sound_events27 as events


class Driver:
    def __init__(self, device, removable):
        self.device, self.removable = device, removable
        self.volumes = []

    def get_identifier(self, kind):
        return self.device

    def get_volumes(self):
        return self.volumes

    def is_removable(self):
        return self.removable

    def is_media_removable(self):
        return self.removable


class Monitor:
    def __init__(self, mounts):
        self.mounts = mounts
        self.signals = {}

    def get_mounts(self):
        return list(self.mounts)

    def connect(self, name, callback):
        self.signals[name] = callback
        return name

    def disconnect(self, name):
        del self.signals[name]


class FeedbackTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.sys = self.root / 'class/block'
        self.sys.mkdir(parents=True)
        self.mounts = []

    def disk(self, name, base_mm, removable=True, usb=False, parts=2):
        tree = self.root / 'devices'
        if usb:
            tree /= 'usb1'
        node = tree / 'block' / name
        node.mkdir(parents=True)
        (node / 'dev').write_text(f'8:{base_mm}')
        (node / 'holders').mkdir()
        (self.sys / name).symlink_to(node)
        drive = Driver('/dev/' + name, removable)
        result = []
        for index in range(1, parts + 1):
            part = node / (name + str(index))
            part.mkdir()
            (part / 'partition').write_text(str(index))
            (part / 'dev').write_text(f'8:{base_mm+index}')
            (part / 'holders').mkdir()
            (self.sys / part.name).symlink_to(part)
            path = '/media/fixture/' + part.name
            root = NS(get_path=lambda path=path: path, is_native=lambda: True)
            volume = NS(get_identifier=lambda kind, name='/dev/'+part.name: name,
                        get_drive=lambda: drive, get_mount=Mock(return_value=None))
            mount = NS(get_volume=lambda volume=volume: volume, get_drive=lambda: drive,
                       get_root=lambda root=root: root)
            volume.get_mount.return_value = mount
            drive.volumes.append(volume)
            result.append((mount, (f'8:{base_mm+index}', path, '/dev/'+part.name)))
        return drive, node, result

    def test_mountinfo_parser_evidence_and_no_network_unknown_or_internal(self):
        drive, node, parts = self.disk('sdx', 0)
        mount, row = parts[0]
        self.assertEqual(events.ready_drive(mount, [row], self.sys), '/dev/sdx')
        self.assertIsNone(events.ready_drive(mount, [], self.sys))
        self.assertIsNone(events.ready_drive(mount, [(row[0], '/wrong', row[2])], self.sys))
        self.assertIsNone(events.ready_drive(mount, [('8:99', row[1], '/dev/sdz1')], self.sys))
        self.assertIsNone(events.ready_drive(mount, None, self.sys))
        drive.removable = False
        self.assertIsNone(events.ready_drive(mount, [row], self.sys))
        _, _, usb = self.disk('sdy', 16, removable=False, usb=True)
        self.assertEqual(events.ready_drive(usb[0][0], [usb[0][1]], self.sys), '/dev/sdy')
        _, _, internal = self.disk('sdz', 32, removable=False)
        self.assertIsNone(events.ready_drive(internal[0][0], [internal[0][1]], self.sys))
        self.assertIsNone(events.ready_drive(NS(get_volume=lambda: None, get_drive=lambda: None), [row], self.sys))
        f = self.root / 'mountinfo'
        f.write_text(r'20 1 8:1 / /media/a\040b rw - ext4 /dev/sdx1 rw'+'\n')
        self.assertEqual(events.kernel_mounts(f), [('8:1','/media/a b','/dev/sdx1')])
        f.write_text('truncated')
        self.assertIsNone(events.kernel_mounts(f))

    def test_single_owner_initial_baseline_coalesced_multi_partition_new_mount_and_removal_silence(self):
        _, _, a = self.disk('sdx',0); _, _, b = self.disk('sdy',16,usb=True)
        rows = [a[0][1]]
        monitor = Monitor([a[0][0]])
        requests = []
        queue = []
        now = [0.]
        def schedule(_delay, cb):
            queue.append(cb)
            return len(queue)
        watch=events.ExternalStorageCues(monitor,schedule,Mock(),emit=requests.append,
                                         read_mounts=lambda: rows,sys_block=self.sys,clock=lambda:now[0])
        watch.start()
        self.assertEqual([], requests)
        self.assertEqual(set(monitor.signals), {'mount-added', 'mount-removed'})
        def update(items, signal):
            monitor.mounts[:]=[m for m,r in items]
            rows[:]=[r for m,r in items]
            monitor.signals[signal](monitor,None)
        update(a,'mount-added')
        monitor.signals['mount-added'](monitor,None)
        self.assertEqual(len(queue),1)
        queue.pop(0)()
        self.assertEqual([],requests) # another partition of an existing disk
        update(a+b,'mount-added')
        monitor.signals['mount-added'](monitor,None)
        queue.pop(0)()
        self.assertEqual(['storage-ready'],requests)
        update(a,'mount-removed')
        queue.pop(0)()
        self.assertEqual(['storage-ready'],requests)
        update(a+b,'mount-added')
        queue.pop(0)()
        self.assertEqual(['storage-ready'],requests) # bouncing cable
        now[0]=4
        update(a,'mount-removed');queue.pop(0)()
        update(a+b,'mount-added');queue.pop(0)()
        self.assertEqual(['storage-ready','storage-ready'],requests)
        watch.stop()
        self.assertEqual({},monitor.signals)

    def test_eject_requires_prior_identity_and_all_parts_unmounted_and_no_holders(self):
        drive,node,parts=self.disk('sdx',0)
        proof=events.capture_eject(parts[0][0], self.sys)
        self.assertIsNotNone(proof)
        monitor=Monitor([])
        for v in drive.volumes: v.get_mount.return_value=None
        self.assertFalse(proof.confirmed(monitor,read_mounts=lambda:[parts[1][1]]))
        self.assertFalse(proof.confirmed(monitor,read_mounts=lambda:[])) # consumed proof
        proof=events.capture_eject(parts[0][0],self.sys)
        drive.volumes[1].get_mount.return_value=parts[1][0]
        self.assertFalse(proof.confirmed(monitor,read_mounts=lambda:[]))
        drive.volumes[1].get_mount.return_value=None
        proof=events.capture_eject(parts[0][0],self.sys)
        monitor.mounts=[parts[0][0]]
        self.assertFalse(proof.confirmed(monitor,read_mounts=lambda:[]))
        monitor.mounts=[]
        proof=events.capture_eject(parts[0][0],self.sys)
        self.assertTrue(proof.confirmed(monitor,read_mounts=lambda:[]))
        self.assertFalse(proof.confirmed(monitor,read_mounts=lambda:[]))
        (node/'sdx1/holders/dm-0').mkdir()
        self.assertIsNone(events.capture_eject(parts[0][0],self.sys))

    def test_storage_monitor_is_never_created_until_opted_in_and_stops_on_master_off(self):
        watch=Mock(running=True)
        factory=Mock(return_value=watch)
        controller=events.StorageCueController(factory)
        for state in ({}, None, {'audio': {'sound_storage_ready': 'true'}},
                      {'audio': {'sound_storage_ready': True, 'system_sounds': False}}):
            controller.configure(state)
        factory.assert_not_called()
        start={'audio': {'sound_storage_ready': True}}
        controller.configure(start)
        controller.configure(dict(start, notifications={'dnd': True}))
        factory.assert_called_once_with()
        watch.start.assert_called_once_with()
        controller.configure({'audio': {'system_sounds': False, 'sound_storage_ready': True}})
        watch.stop.assert_called_once_with()
        self.assertIsNone(controller.watch)

    def test_missing_kernel_readback_never_emits(self):
        _,_,parts=self.disk('sdx',0)
        monitor=Monitor([])
        callbacks=[]; requests=[]; rows=[None]
        watch=events.ExternalStorageCues(monitor,lambda _d,cb: callbacks.append(cb) or 1,
            Mock(),emit=requests.append,sys_block=self.sys,read_mounts=lambda:rows[0])
        watch.start()
        monitor.mounts=[parts[0][0]]
        monitor.signals['mount-added'](monitor,None)
        callbacks.pop()()
        self.assertEqual([],requests)
        rows[0]=[parts[0][1]]
        monitor.signals['mount-added'](monitor,None)
        callbacks.pop()()
        self.assertEqual([],requests) # first trustworthy baseline, not a new cue

if __name__=='__main__':
    unittest.main()
