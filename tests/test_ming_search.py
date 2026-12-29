"""Ming Search contracts. All directories, launch records and AI responses are synthetic."""
import ast
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1] / "apps/ming-search"
with patch.object(sys, "path", [str(SOURCE), *sys.path]):
    import broker
    import ming_search as search
    import pictures


def results(query, scope="全部", apps=(), files=()):
    return search.search(query, scope, apps, files)


class SearchTests(unittest.TestCase):
    def test_local_intents_are_review_steps_only(self):
        cases = {"连不上 Wi-Fi": "network", "无法上网": "network", "无线网连不上": "network",
                 "连不上Wi‑Fi": "network", "WiFi 断了": "network", "蓝牙": "network",
                 "系统更新": "ming-updates", "检查更新": "ming-updates", "进程": "ming-monitor",
                 "清理缓存": "ming-care", "帮我提取文档要点": "summary", "给这段录像加字幕": "ming-media-assist",
                 "帮我把桌面上的照片归类": "sort", "图片批量重命名": "rename",
                 "登录": "account", "分辨率": "display", "备份": "ming-backup"}
        for query, target in cases.items():
            with self.subTest(query=query):
                self.assertEqual(target, results(query)[0].target)
        network, repair = results("连不上 Wi-Fi")[:2]
        self.assertEqual(["/usr/local/bin/ming-settings", "--page", "network"], search.command(network))
        self.assertEqual(["/usr/local/bin/ming-settings", "--page", "hardware"], search.command(repair))
        self.assertEqual("update", results("查看应用更新", "设置")[0].target)
        self.assertEqual("preview", results("整理桌面")[0].kind)
        self.assertFalse(results("随便说句话"))
        with self.assertRaises(ValueError):
            search.command(search.Hit("", "", "tool", "custom-command"))

    def test_app_alias_and_result_scopes(self):
        app = search.Hit("若蘅", "网页", "app", "ming-browser.desktop")
        file = search.Hit("若蘅.txt", "文档", "file", "/synthetic/若蘅.txt")
        self.assertEqual([app], results("打开浏览器", "应用", [app], [file]))
        self.assertEqual([app, file], results("若蘅", "全部", [app], [file]))
        self.assertEqual([file], results("若蘅", "文件", [app], [file]))
        self.assertEqual([], results("若蘅", "设置", [app], [file]))
        self.assertEqual([app], results("Firefox", "全部", [app], []))
        self.assertEqual(file, results("", "全部", [], [file])[0])

    def test_missing_tools_and_duplicate_desktop_actions(self):
        app = search.Hit("更新中心", "系统设置", "app", "ming-updates.desktop")
        hits = search.search("更新中心", "全部", [app], [], active_ids={"ming-updates"})
        self.assertEqual(len([hit for hit in hits if hit.kind in ("tool", "app")]), 1)
        self.assertEqual(search.search("更新中心", "应用", [app], []), [app])
        self.assertEqual(search.search("更新中心", "操作", [], [], active_ids=set()), [])
        self.assertEqual(search.search("", "全部", [], [], active_ids=set())[1].target, "update")
        self.assertEqual(search.search("", "全部", [], [], active_ids={"ming-updates"})[1].target,
                         "ming-updates")

    def test_hot_catalog_normalization_excludes_queries_and_files(self):
        search.catalog_terms.cache_clear()
        self.addCleanup(search.catalog_terms.cache_clear)
        apps = [search.Hit(f"应用 {n}", "桌面工具 Example", "app", f"sample-{n}.desktop")
                for n in range(200)]
        results("example", "应用", apps)
        baseline = search.catalog_terms.cache_info()
        self.assertEqual(baseline.misses, len(apps))
        for term in ("应用", "SAMPLE", "Ｅｘａｍｐｌｅ", "工具", "查无此项"):
            hits = results(term, "应用", apps)
            self.assertEqual(hits, [] if term == "查无此项" else apps[:40])
        private = search.Hit("仅此一份.txt", "临时目录", "file", "/fake/仅此一份.txt")
        self.assertEqual([private], results("仅此", "文件", files=[private]))
        after = search.catalog_terms.cache_info()
        self.assertEqual(after.misses, baseline.misses)
        self.assertEqual(after.hits - baseline.hits, 5 * len(apps))

    def test_store_handoff_treats_query_as_one_data_argument(self):
        for query, text in [("请帮我下载安装微信", "微信"), ("下载微信", "微信"),
                            ("安装 VS Code", "VS Code"), ("找一个浏览器", "浏览器"),
                            ("微信怎么下载？", "微信"), ("下载并安装 QQ", "QQ"),
                            ("下载 --local-deb=/tmp/x ; true", "--local-deb=/tmp/x ; true")]:
            with self.subTest(query=query):
                hit = results(query)[0]
                self.assertEqual("store", hit.kind)
                self.assertEqual(["/usr/local/bin/ming-store", "--search=" + text], search.command(hit))
        self.assertFalse(results("--local-deb=/tmp/x"))
        self.assertFalse(results("下载目录"))

    def test_safe_numeric_grammar_and_error_handling(self):
        for query, value in [("12 × (3+1) =", "48"), ("0.1+0.2", "0.3"), ("200×15%", "30"),
                             ("=６÷３", "2")]:
            self.assertEqual(value, results(query)[0].target)
        for query in ["1/0", "2**20", "(" * 500 + "1+2" + ")" * 500, "1e999+1"]:
            self.assertEqual("hint", results(query)[0].kind)
        self.assertFalse(results("__import__('os').getcwd()"))
        self.assertFalse(results("pwd && echo 1+1"))

    def test_no_shell_or_expression_evaluation(self):
        for source in SOURCE.glob("*.py"):
            tree = ast.parse(source.read_text())
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    self.assertNotIn(ast.unparse(node.func), ("eval", "exec", "os.system", "os.popen"))
                    self.assertFalse(any(k.arg == "shell" for k in node.keywords))


class LocalFiles(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.home = self.root / "Home"
        self.home.mkdir()
        self.storage = search.shared("ming-storage27.py")
        info = self.home.stat()
        self.volume = self.storage.Root(self.home, info.st_dev, info.st_ino, 0, 0, False, False)
        self.inventory = self.storage.Inventory((self.volume,), frozenset({self.home / "mounted"}))

    def query(self, text, recents=(), **kwargs):
        return search.local_files(self.home, recents, text, search.Token(),
                                  inventory=self.inventory, **kwargs)

    def test_bounded_cancellable_filename_matches_without_content(self):
        for name in ["账单.txt", "一般.txt", "文档/账单.pdf", ".hidden/账单.txt", "mounted/账单.txt"]:
            file = self.home / name
            file.parent.mkdir(exist_ok=True)
            file.write_text("账单", encoding="utf-8")
        (self.home / "账单.link").symlink_to(self.home / "一般.txt")
        os.mkfifo(self.home / "账单.pipe")
        matches, partial = self.query("账单")
        self.assertEqual({"账单.txt", "账单.pdf"}, {m.title for m in matches})
        self.assertFalse(partial)
        self.assertEqual(matches, self.query("帮我找一下账单")[0])
        self.assertEqual(2, len(results("帮我找一下账单", files=matches)))
        _, partial = self.query("账单", limit=1)
        self.assertTrue(partial)
        token = search.Token()
        token.cancelled = True
        with self.assertRaises(search.Cancelled):
            search.local_files(self.home, [], "账单", token, inventory=self.inventory)

    def test_private_paths_remote_links_and_missing_recents_excluded(self):
        items = [self.home / "可见.txt", self.home / ".隐私", self.root / "outside"]
        for path in items:
            path.touch()
        links = ["smb://example.invalid/remote", "file://remote/example", (self.home / "gone").as_uri()]
        links += [path.as_uri() for path in items]
        hits, _ = self.query("", links)
        self.assertEqual(["可见.txt"], [m.title for m in hits])
        self.assertEqual("recent", hits[0].kind)
        with patch.object(self.storage, "discover", return_value=self.inventory):
            self.assertEqual(("document", items[0].as_uri()), search.file_action(self.home, hits[0]))
            items[0].unlink()
            items[0].symlink_to(items[-1])
            with self.assertRaises(ValueError):
                search.file_action(self.home, hits[0])

    def test_unrecognized_or_executable_files_only_reveal_directory(self):
        for name in ["demo.desktop", "demo.sh", "demo.deb", "demo.txt"]:
            target = self.home / name
            target.touch()
            if name == "demo.txt":
                target.chmod(0o700)
        with patch.object(self.storage, "discover", return_value=self.inventory):
            hits, _ = self.query("demo")
            self.assertEqual(4, len(hits))
            for item in hits:
                self.assertEqual(("folder", str(self.home)), search.file_action(self.home, item))


class FakeBroker:
    class AccountError(Exception):
        def __init__(self, code):
            self.code = code

    def __init__(self):
        self.calls = []
        self.state = {"loggedIn": True, "username": "演示账户", "revision": "a" * 64}
        self.allowed = True

    def session(self):
        return dict(self.state)

    def preferences(self):
        return {"ming-search.chat": self.allowed}

    def _request(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return {"choices": [{"message": {"content": "打开终端\n这是纯文本"}}]}


class ConsentTests(unittest.TestCase):
    @staticmethod
    def send(service, confirmed, revision="a" * 64):
        packet = json.dumps({"confirmed": confirmed, "revision": revision}).encode()
        return broker.run("send", io.BytesIO(packet), service)

    def test_local_account_only_exposes_name_and_revision(self):
        service = FakeBroker()
        service.state["extra"] = "private"
        self.assertEqual({"username": "演示账户", "revision": "a" * 64},
                         broker.run("account", None, service))
        del service.state["username"]
        self.assertIn("未提供用户名", broker.account(service)["username"])
        for revision in (None, "", "a" * 63, "g" * 64):
            service.state["revision"] = revision
            self.assertIn("重新预览", broker.run("account", None, service)["error"])
        for code, message in ((None, "登录"), ("keyring", "密钥环"), ("expired", "过期"), ("offline", "网络")):
            service.state = {"loggedIn": False, "error": code}
            self.assertIn(message, broker.run("account", None, service)["error"])
        self.assertFalse(service.calls)

    def test_confirmed_json_is_the_entire_request(self):
        service = FakeBroker()
        selection = "  只发这段\n保留空格。 "
        for summary in (False, True):
            body = broker.preview(selection, summary)
            payload = json.loads(body)
            self.assertEqual({"model", "stream", "max_tokens", "messages"}, set(payload))
            self.assertEqual({"role": "user", "content": selection}, payload["messages"][-1])
            self.assertEqual(2 if summary else 1, len(payload["messages"]))
            self.assertFalse(service.calls)
            reply = self.send(service, body)["answer"]
            self.assertEqual("打开终端\n这是纯文本", reply)
            args, kwargs = service.calls.pop()
            self.assertEqual(("POST", "/v1/chat/completions", payload), args)
            self.assertEqual({"timeout": 70, "app": "ming-search", "revision": "a" * 64}, kwargs)
            payload["unreviewed"] = True
            with self.assertRaises(ValueError):
                broker.ask(json.dumps(payload), service, revision="a" * 64)
            self.assertFalse(service.calls)

    def test_hidden_characters_are_visible_and_round_trip(self):
        service = FakeBroker()
        controls = "\u202e\u2069\u2028\u200b\u200d\ufeff\ufe0f\u034f\u2800\U000e0001"
        for selection in ('测试"\\u202e' + controls + "\t\n", "\U000e0001" * 6000):
            body = broker.preview(selection, True)
            self.assertTrue(all(char not in body for char in controls))
            self.assertIn("answer", self.send(service, body))
            args, _ = service.calls.pop()
            self.assertEqual(selection, args[2]["messages"][-1]["content"])
        body = broker.preview("内容\u202e").replace("\\u202e", "\u202e")
        self.assertIn("error", self.send(service, body))
        self.assertFalse(service.calls)

    def test_changed_login_or_revocation_invalidates_preview_and_answer(self):
        body = broker.preview("问题")
        for change, message in (("switch", "重新预览"), ("logout", "登录"), ("revoke", "授权")):
            service = FakeBroker()

            def invalidate():
                if change == "switch":
                    service.state["revision"] = "b" * 64  # Same display name.
                elif change == "logout":
                    service.state["loggedIn"] = False
                else:
                    service.allowed = False

            def late(*args, **kwargs):
                invalidate()
                return {"choices": [{"message": {"content": "迟到的回答"}}]}

            with patch.object(service, "_request", side_effect=late) as call:
                result = self.send(service, body)
                self.assertIn(message, result["error"])
                self.assertNotIn("answer", result)
                call.assert_called_once()
            self.assertIn(message, self.send(service, body)["error"])
            self.assertFalse(service.calls)

    def test_offline_and_invalid_responses_are_not_retried(self):
        service = FakeBroker()
        for invalid in ("", " ", "a" * 6001, "a\0b", "\ud800"):
            with self.assertRaises(ValueError):
                broker.preview(invalid)
        for code, message in (("auth", "登录"), ("denied", "授权"), ("offline", "网络"), ("conflict", "重新预览")):
            with patch.object(service, "_request", side_effect=service.AccountError(code)) as call:
                self.assertIn(message, self.send(service, broker.preview("问题"))["error"])
                call.assert_called_once()
        with patch.object(service, "_request", return_value={"choices": []}) as call:
            self.assertIn("文字", self.send(service, broker.preview("问题"))["error"])
            call.assert_called_once()


class PictureTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.first = self.root / "a.jpg"
        self.second = self.root / "b.png"
        self.first.write_bytes(b"one")
        self.second.write_bytes(b"two")
        (self.root / ".hidden.jpg").touch()
        (self.root / "c.jpg").symlink_to(self.first)
        (self.root / "foo.txt").touch()
        self.folder = self.root / pictures.FOLDER

    def test_sort_is_preview_first_then_undo_preserves_new_items(self):
        plan = pictures.preview(self.root, "sort")
        self.assertFalse(self.folder.exists())
        self.assertEqual(["a.jpg", "b.png"], [item.before for item in plan.changes])
        done, skipped = pictures.apply(plan)
        self.assertFalse(skipped)
        self.first.write_bytes(b"new")
        undone, skipped = pictures.apply(done, True)
        self.assertEqual(["a.jpg"], skipped)
        self.assertEqual(1, len(undone.changes))
        self.assertEqual(b"new", self.first.read_bytes())
        self.assertEqual(b"one", (self.folder / "a.jpg").read_bytes())
        self.assertEqual(b"two", self.second.read_bytes())

    def test_rename_prefix_and_target_conflicts(self):
        for invalid in ["", "   ", "/tmp", "../X", ".secret", "a\nb", "a" * 41]:
            with self.assertRaises(ValueError):
                pictures.preview(self.root, "rename", invalid)
        plan = pictures.preview(self.root, "rename", "旅行")
        self.assertTrue(self.first.exists())
        (self.root / "旅行-001.jpg").write_bytes(b"existing")
        done, skipped = pictures.apply(plan)
        self.assertEqual(["a.jpg"], skipped)
        self.assertEqual(b"existing", (self.root / "旅行-001.jpg").read_bytes())
        self.assertEqual(b"two", (self.root / "旅行-002.png").read_bytes())
        _, skipped = pictures.apply(done, True)
        self.assertFalse(skipped)
        self.assertEqual(b"two", self.second.read_bytes())

    def test_replaced_sources_and_directory_never_overwrite(self):
        self.folder.mkdir()
        (self.folder / "a.jpg").write_bytes(b"untouched")
        plan = pictures.preview(self.root, "sort")
        self.assertTrue(plan.changes[0].conflict)
        self.second.write_bytes(b"changed")
        done, skipped = pictures.apply(plan)
        self.assertEqual(2, len(skipped))
        self.assertFalse(done.changes)
        self.assertEqual(b"untouched", (self.folder / "a.jpg").read_bytes())
        self.folder.rename(self.root / "other")
        self.folder.symlink_to(self.root / "other")
        with self.assertRaises((ValueError, OSError)):
            pictures.apply(plan)
        self.assertTrue(self.first.exists())
