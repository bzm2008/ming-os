import http.client
from pathlib import Path
import tempfile
import threading
import unittest

import compare


class BrowserTests(unittest.TestCase):
    def test_ready_requires_page_specific_post(self):
        beats = {}
        with compare.ThreadingHTTPServer(("127.0.0.1", 0),
                                         compare.handler_for({"/a", "/b"}, beats)) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                for method, path, status in [("GET", "/a", 200), ("GET", "/b", 200),
                                             ("POST", "/unknown/ready", 404),
                                             ("POST", "/a/ready", 204)]:
                    client = http.client.HTTPConnection(*server.server_address, timeout=2)
                    client.request(method, path)
                    response = client.getresponse()
                    self.assertEqual(response.status, status)
                    if method == "GET":
                        self.assertEqual(response.read(), compare.PAGE)
                    client.close()
                self.assertEqual(set(beats), {"/a"})
            finally:
                server.shutdown()

    def test_pss_and_cpu_coverage(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for pid, ppid, sid in [(9, 1, 9), (10, 9, 9), (11, 10, 11), (12, 1, 12)]:
                proc = root / str(pid)
                proc.mkdir()
                (proc / "stat").write_text(f"{pid} (a ) b) S {ppid} 0 {sid} " + "0 " * 7 + "1 2 3 4")
                (proc / "smaps_rollup").write_text("Pss: 42 kB\nPss_Anon: 41 kB\n")
            self.assertEqual(compare.snapshot(9, root), {
                "processes": 3, "pss_missing": 0, "pss_kib": 126, "cpu_ticks": 30})
            (root / "10" / "smaps_rollup").write_text("Rss: 84 kB\n")
            sample = compare.snapshot(9, root)
            self.assertEqual(sample["pss_missing"], 1)
            self.assertIsNone(sample["pss_kib"])

    def test_browser_command(self):
        for binary in ["firefox-esr", "chromium"]:
            args = compare.command(binary, Path("/tmp/example/profile"), ["http://127.0.0.1/"])
            self.assertTrue(any("/tmp/example/profile" in arg for arg in args))
            self.assertFalse(any("sandbox" in arg or "headless" in arg for arg in args))


if __name__ == "__main__":
    unittest.main()
