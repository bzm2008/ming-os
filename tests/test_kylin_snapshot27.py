"""Negative controls for a static-only comparison. No key material or repository access."""
from pathlib import Path
import gzip
import runpy
import unittest


ROOT=Path(__file__).resolve().parents[1]
qa=runpy.run_path(str(ROOT/"tools/qa/brands27/kylin_snapshot.py"))


class IndexTest(unittest.TestCase):
    def test_exact_key_only_and_no_import(self):
        self.assertEqual(len(qa["SOURCE"]),5)
        self.assertEqual([p for p in qa["SOURCE"] if p.endswith(".deb")],["key.deb"])
        with self.assertRaises(ValueError):
            qa["ring_bytes"](b"not an archive")
        with self.assertRaises(KeyError):
            qa["pinned"]("other",b"")
        self.assertNotIn("apt-key add",(ROOT/".github/workflows/ming-27-kylin-index.yml").read_text())

    def test_signature_comparison_never_silently_ignores_bad_status(self):
        tag=qa["CLAIMED_SIGNER"]
        row="[GNUPG:] GOODSIG synthetic\n[GNUPG:] VALIDSIG "+tag+"\n"
        good=qa["signature"](row,0)
        self.assertTrue(good["matches_claimed_signer"] and good["valid_with_packaged_key"])
        self.assertFalse(qa["signature"](row.replace(tag,"0"*40),0)["matches_claimed_signer"])
        self.assertFalse(qa["signature"](row,2)["valid_with_packaged_key"])
        for bad in ("",row+row,row+"[GNUPG:] KEYEXPIRED 0\n",row+"[GNUPG:] NO_PUBKEY ABC\n",
                    row+"[GNUPG:] BADSIG synthetic\n","[GNUPG:] GOODSIG synthetic\n"):
            self.assertFalse(qa["signature"](bad,0)["valid_with_packaged_key"])

    def test_size_digest_and_record_must_be_unambiguous(self):
        path="all/binary-amd64/Packages.gz"
        data=b"local-only"
        row=" "+qa["sha"](data)+" "+str(len(data))+" "+path+"\n"
        qa["hash_line"](row,path,data)
        for text in (row+row,row.replace("amd64","arm64"),row.replace(" 10 "," 11 "),row.upper()):
            with self.assertRaises(ValueError):
                qa["hash_line"](text,path,data)
        with self.assertRaises(ValueError):
            list(qa["packages"](gzip.compress(b"Package: a\nPackage: b\n\n")))
