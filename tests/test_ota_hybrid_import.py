"""Only the selected user cache file, signed size and digest can reach root cache."""
import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from assets import ming_ota_import as importer

NAME="ming-os-test.iso"
DATA=b"synthetic signed ISO bytes"*20
SHA=hashlib.sha256(DATA).hexdigest()

class CacheImport(unittest.TestCase):
    def test_import_binds_size_and_digest_without_copying_untrusted_state(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp).resolve()
            user, dest=root/"user",root/"root"
            user.mkdir(mode=0o700); dest.mkdir(mode=0o700)
            original=user/NAME
            original.write_bytes(DATA)
            result=importer.import_file(user,os.geteuid(),NAME,len(DATA),SHA,dest)
            self.assertEqual(result.name,NAME+"."+SHA+".tmp")
            self.assertEqual(result.read_bytes(),DATA)
            self.assertEqual(original.read_bytes(),DATA)
            self.assertEqual(result.stat().st_mode&0o777,0o600)
            original.write_bytes(b"X"*len(DATA))
            with self.assertRaises(importer.Refused):
                importer.import_file(user,os.geteuid(),NAME,len(DATA),SHA,dest)
            self.assertEqual(result.read_bytes(),DATA)

    def test_bad_identity_or_symlink_cannot_replace_verified_prefix(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp).resolve()
            user,dest,other=root/"user",root/"root",root/"other"
            user.mkdir(mode=0o700); dest.mkdir(mode=0o700); other.write_bytes(DATA)
            (user/NAME).symlink_to(other)
            keep=dest/(NAME+"."+SHA+".tmp")
            keep.write_bytes(b"older prefix")
            with self.assertRaises((OSError,importer.Refused)):
                importer.import_file(user,os.geteuid(),NAME,len(DATA),SHA,dest)
            (user/NAME).unlink()
            (user/NAME).write_bytes(DATA)
            (user/NAME).chmod(0o666)
            with self.assertRaises(importer.Refused):
                importer.import_file(user,os.geteuid(),NAME,len(DATA),SHA,dest)
            (user/NAME).unlink()
            os.link(other,user/NAME)
            with self.assertRaises(importer.Refused):
                importer.import_file(user,os.geteuid(),NAME,len(DATA),SHA,dest)
            self.assertEqual(keep.read_bytes(),b"older prefix")
            self.assertEqual(set(dest.iterdir()),{keep})

if __name__=="__main__":
    unittest.main()
