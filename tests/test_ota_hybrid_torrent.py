"""No network or keys here; signed/transport fixtures live in Linux CI."""
from hashlib import sha1, sha256
import os
from pathlib import Path
import tempfile
import unittest

from assets import ming_ota_torrent as torrent

NAME = "ming-os-test-amd64.iso"
DATA = bytes(range(251)) * 660
SHA = sha256(DATA).hexdigest()
URL = "https://downloads.sca-hub.cn/ota/" + SHA + ".iso"
PIECE = 16384
INFO = {b"name": NAME.encode(), b"length": len(DATA), b"piece length": PIECE,
        b"pieces": b"".join(sha1(DATA[i:i+PIECE]).digest() for i in range(0,len(DATA),PIECE))}
TRACKERS = [torrent.NATIVE_TRACKER, torrent.WEB_TRACKER]


def fixture(info=INFO, *, url=URL, trackers=TRACKERS, extra=None):
    body = {b"info": info, b"announce": trackers[0].encode(),
            b"announce-list": [[t.encode()] for t in trackers], b"url-list": [url.encode()]}
    body.update(extra or {})
    raw = torrent.bencode(body)
    return raw, {"schema_version": 1, "iso_sha256":SHA, "filename":NAME, "size":len(DATA),
                 "infohash":sha1(torrent.bencode(info)).hexdigest(), "torrent_sha256":sha256(raw).hexdigest(),
                 "torrent_url": "https://downloads.sca-hub.cn/ota/" + SHA + ".torrent",
                 "trusted_comment": torrent.COMMENT, "signature":"fixture"}


class MetainfoContracts(unittest.TestCase):
    def test_exact_info_and_canonical_webseed(self):
        raw, desc = fixture()
        target = torrent.Release(NAME, len(DATA), SHA, URL)
        checked = torrent.validate_metainfo(raw, desc, target)
        self.assertEqual(checked.infohash, desc["infohash"])
        self.assertEqual(checked.native_trackers, [torrent.NATIVE_TRACKER])
        self.assertEqual(checked.piece_size, PIECE)
        self.assertEqual(checked.pieces, INFO[b"pieces"])

    def test_seoul_tracker_and_r2_roles_are_exact_and_disjoint(self):
        native="https://ming.sca-hub.cn/ota/tracker/announce"
        web="wss://ming.sca-hub.cn/ota/tracker/ws"
        self.assertEqual((torrent.NATIVE_TRACKER,torrent.WEB_TRACKER),(native,web))
        raw,desc=fixture(trackers=[native,web])
        release=torrent.Release(NAME,len(DATA),SHA,URL)
        self.assertEqual(torrent.validate_metainfo(raw,desc,release).native_trackers,[native])
        wrong_seed="https://ming.sca-hub.cn/ota/"+SHA+".iso"
        raw,desc=fixture(url=wrong_seed,trackers=[native,web])
        with self.assertRaises(torrent.Refused):
            torrent.validate_metainfo(raw,desc,torrent.Release(NAME,len(DATA),SHA,wrong_seed))
        for bad in (["https://downloads.sca-hub.cn/ota/tracker/announce",web],
                    [native,"wss://downloads.sca-hub.cn/ota/tracker/ws"],
                    ["https://ming.sca-hub.cn:443/ota/tracker/announce",web],
                    [native+"?x=1",web]):
            raw,desc=fixture(trackers=bad)
            with self.assertRaises(torrent.Refused):
                torrent.validate_metainfo(raw,desc,release)

    def test_https_gate_rejects_cross_role_wrong_host_or_ambiguous_url(self):
        native="https://ming.sca-hub.cn/ota/tracker/announce?info_hash=%01"
        self.assertEqual(torrent.https_role(native),"tracker")
        self.assertEqual(torrent.https_role(URL),"iso")
        self.assertEqual(torrent.https_role(torrent.BASE+SHA+".torrent"),"torrent")
        self.assertEqual(torrent.https_role(torrent.BASE+SHA+".torrent.json"),"descriptor")
        for bad in ("https://ming.sca-hub.cn/ota/"+SHA+".iso",
                    "https://ming.sca-hub.cn/ota/"+SHA+".torrent.json",
                    "https://downloads.sca-hub.cn/ota/tracker/announce?info_hash=%01",
                    "https://ming.sca-hub.cn/ota/tracker/announce",
                    "https://ming.sca-hub.cn:443/ota/tracker/announce?x=1",
                    "https://ming.sca-hub.cn/ota/tracker/announce?x=1#fragment",
                    "https://evil.invalid/"+SHA+".iso",URL+"?redirect=1"):
            with self.subTest(bad=bad),self.assertRaises(torrent.Refused):
                torrent.https_role(bad)

    def test_rejects_wrong_metadata_and_dangerous_paths(self):
        target = torrent.Release(NAME, len(DATA), SHA, URL)
        variants = [
            fixture({**INFO, b"name":b"../disk.iso"}),
            fixture({**INFO, b"files":[]}),
            fixture({**INFO, b"length":len(DATA)+1}),
            fixture({**INFO, b"pieces":b"x"*20}),
            fixture({**INFO, b"piece length":12345}),
            fixture({**INFO, b"meta version":2}),
            fixture(url="https://unknown.invalid/iso"),
            fixture(trackers=["http://127.0.0.1:9999/announce", torrent.WEB_TRACKER]),
            fixture(extra={b"httpseeds":[b"https://unknown.invalid"]}),
        ]
        for raw, desc in variants:
            with self.subTest(desc=desc), self.assertRaises(torrent.Refused):
                torrent.validate_metainfo(raw, desc, target)

    def test_binding_tamper_and_duplicate_bencode(self):
        raw, desc = fixture()
        target = torrent.Release(NAME,len(DATA),SHA,URL)
        for field, value in (("infohash","1"*40),("torrent_sha256","2"*64),
                             ("iso_sha256","3"*64),("size",0),("filename","other.iso"),
                             ("torrent_url","https://outside.invalid/test.torrent")):
            with self.subTest(field=field), self.assertRaises(torrent.Refused):
                torrent.validate_metainfo(raw, {**desc,field:value}, target)
        with self.assertRaises(torrent.Refused):
            torrent.bdecode(b"d1:ai1e1:ai2ee")
        with self.assertRaises(torrent.Refused):
            torrent.bdecode(b"l" * 80 + b"e" * 80)

    def test_resume_exports_only_contiguous_verified_pieces(self):
        raw, desc = fixture()
        target = torrent.Release(NAME,len(DATA),SHA,URL)
        checked = torrent.validate_metainfo(raw,desc,target)
        with tempfile.TemporaryDirectory() as tmp:
            src=Path(tmp)/"sparse"
            dest=Path(tmp)/"old-prefix"
            src.write_bytes(DATA[:PIECE*2]+b"x"*PIECE+DATA[PIECE*3:])
            dest.write_bytes(DATA[:100])
            self.assertEqual(torrent.salvage_prefix(src,dest,checked,target),PIECE*2)
            self.assertEqual(dest.read_bytes(),DATA[:PIECE*2])
            src.write_bytes(DATA[:PIECE]+b"x"*(PIECE*2))
            self.assertEqual(torrent.salvage_prefix(src,dest,checked,target),0)
            self.assertEqual(dest.read_bytes(),DATA[:PIECE*2])

    def test_explicit_positive_cap_and_no_post_completion_seeding(self):
        for invalid in (0,1025,-1,False):
            with self.assertRaises(torrent.Refused):
                torrent.aria_args("/usr/bin/aria2c",Path("/test/meta"),Path("/test"),invalid)
        options=torrent.aria_args("/usr/bin/aria2c",Path("/test/meta"),Path("/test"),128)
        for option in ("--max-overall-upload-limit=128K","--max-upload-limit=128K","--seed-time=0",
                       "--enable-dht=false","--enable-dht6=false","--enable-peer-exchange=false","--no-conf=true"):
            self.assertIn(option,options)
        with self.assertRaises(torrent.Refused):
            torrent.strict_json(b'{"size":1,"size":2}')

    def test_whole_sha_remains_mandatory_even_if_piece_hashes_are_valid(self):
        raw, desc = fixture()
        target = torrent.Release(NAME,len(DATA),SHA,URL)
        checked = torrent.validate_metainfo(raw,desc,target)
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"wrong"; p.write_bytes(DATA)
            wrong=torrent.Release(NAME,len(DATA),"0"*64,URL)
            self.assertFalse(torrent.complete(p,wrong))
            self.assertTrue(torrent.complete(p,target))


if __name__=="__main__":
    unittest.main()
