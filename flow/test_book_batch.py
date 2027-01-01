# -*- coding: utf-8 -*-
"""book_batch.py 的离线单测：不连微信、不发消息、不访问外网（下载用本机回环 HTTP 服务）。"""
from __future__ import annotations

import argparse
import asyncio
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import book_batch
from wechat_flow import FlowError

SAMPLE_PAYLOAD = "《测试书》\n第一章 开头\n这是正文，包含中文标点：“你好”。\n".encode("utf-8")


class ParseBookListTest(unittest.TestCase):
    def test_real_sample_head_and_tail(self):
        text = "\n".join([
            "1、找想见他要预约，那就不见了",
            "2、找二十年的暗恋止于第三十天",
            "3、找心软有期，爱你到此",
            "29、找姑姑穿我娘的嫁衣拜堂，我带娘分家后，奶奶跪着来求",
            "30、找渣男嫌我扫兴，我及时止损让他全盘出局",
        ])
        titles = book_batch.parse_book_list(text)
        self.assertEqual(len(titles), 5)
        self.assertEqual(titles[0], "想见他要预约，那就不见了")
        self.assertFalse(titles[0].startswith("找"))
        self.assertEqual(titles[-1], "渣男嫌我扫兴，我及时止损让他全盘出局")

    def test_numbering_variants_and_blank_lines(self):
        text = "\ufeff1. 找赴青云\n\n  2）找你怎么不勾引我了  \n3：找错把重欲系丈夫自厌值当爱意值后\n4、本来就带书名\n"
        self.assertEqual(
            book_batch.parse_book_list(text),
            ["赴青云", "你怎么不勾引我了", "错把重欲系丈夫自厌值当爱意值后", "本来就带书名"],
        )

    def test_duplicates_deduped_preserving_order(self):
        text = "1、找甲\n2、找乙\n3、找甲\n"
        self.assertEqual(book_batch.parse_book_list(text), ["甲", "乙"])

    def test_malformed_line_raises_with_line_number(self):
        with self.assertRaises(FlowError) as cm:
            book_batch.parse_book_list("1、找甲\n\n这一行不是书单格式\n3、找丙\n")
        self.assertEqual(cm.exception.code, "list_parse_error")
        self.assertEqual(cm.exception.extra.get("line"), 3)

    def test_empty_title_after_prefix_raises(self):
        for bad in ("1、找\n", "1、找   \n"):
            with self.assertRaises(FlowError) as cm:
                book_batch.parse_book_list(bad)
            self.assertEqual(cm.exception.code, "list_parse_error")

    def test_empty_list_raises(self):
        with self.assertRaises(FlowError) as cm:
            book_batch.parse_book_list("\n  \n")
        self.assertEqual(cm.exception.code, "list_parse_error")

    def test_read_utf8_bom_file(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "小程序风.txt"
            p.write_bytes(("1、找想见他要预约，那就不见了\n2、找心软有期，爱你到此\n").encode("utf-8-sig"))
            self.assertEqual(book_batch.read_book_list(p), ["想见他要预约，那就不见了", "心软有期，爱你到此"])


class SafeFilenameTest(unittest.TestCase):
    def test_illegal_chars_replaced(self):
        self.assertEqual(book_batch.safe_filename('A/B:C*D?E"F<G>H|I'), "A_B_C_D_E_F_G_H_I.txt")

    def test_trailing_dots_and_spaces_removed(self):
        self.assertEqual(book_batch.safe_filename("书名...  "), "书名.txt")

    def test_fullwidth_punctuation_kept(self):
        self.assertEqual(book_batch.safe_filename("和离而已，夫君你哭什么？"), "和离而已，夫君你哭什么？.txt")

    def test_reserved_name_guarded(self):
        self.assertEqual(book_batch.safe_filename("CON"), "_CON.txt")
        self.assertEqual(book_batch.safe_filename("nul"), "_nul.txt")

    def test_long_name_truncated(self):
        name = book_batch.safe_filename("长" * 500)
        self.assertTrue(name.endswith(".txt"))
        self.assertLessEqual(len(name) - 4, book_batch.MAX_STEM_CHARS)

    def test_empty_raises(self):
        for bad in ("", "   ", "...", ". . ."):
            with self.assertRaises(FlowError):
                book_batch.safe_filename(bad)
        # 全是非法字符时替换成下划线后仍是非空合法文件名，不算空名
        self.assertEqual(book_batch.safe_filename("???"), "___.txt")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        routes = {
            "/ok": (200, SAMPLE_PAYLOAD),
            "/empty": (200, b""),
            "/missing": (404, b"not found"),
            "/big": (200, b"x" * 500),
        }
        status, body = routes.get(self.path, (404, b"unknown"))
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class DownloadTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def url(self, path):
        return f"http://127.0.0.1:{self.port}{path}"

    def test_success_writes_exact_bytes_atomically(self):
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "书.txt"
            n = book_batch.download_to(self.url("/ok"), target, timeout=10, max_bytes=10 * 1024 * 1024)
            self.assertEqual(n, len(SAMPLE_PAYLOAD))
            self.assertEqual(target.read_bytes(), SAMPLE_PAYLOAD)
            self.assertFalse(target.with_name(target.name + ".part").exists())

    def test_404_fails_leaves_no_target_no_part(self):
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "书.txt"
            with self.assertRaises(book_batch.DownloadError) as cm:
                book_batch.download_to(self.url("/missing"), target, timeout=10)
            self.assertIn("404", str(cm.exception))
            self.assertFalse(target.exists())
            self.assertFalse(target.with_name(target.name + ".part").exists())

    def test_empty_body_fails_leaves_nothing(self):
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "书.txt"
            with self.assertRaises(book_batch.DownloadError):
                book_batch.download_to(self.url("/empty"), target, timeout=10)
            self.assertFalse(target.exists())
            self.assertFalse(target.with_name(target.name + ".part").exists())

    def test_too_large_fails_and_cleans_part(self):
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "书.txt"
            with self.assertRaises(book_batch.DownloadError):
                book_batch.download_to(self.url("/big"), target, timeout=10, max_bytes=100)
            self.assertFalse(target.exists())
            self.assertFalse(target.with_name(target.name + ".part").exists())

    def test_non_http_scheme_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "书.txt"
            with self.assertRaises(book_batch.DownloadError):
                book_batch.download_to("file:///C:/Windows/win.ini", target)
            self.assertFalse(target.exists())


class PrepareTest(unittest.TestCase):
    def _ns(self, **kw):
        base = dict(group="何以解忧唯有富", list_file=None, book=None, out_dir="", pick=1, mention="@云容",
                    timeout=180.0, poll=1.0, gap_min=1.5, gap_max=4.0, wait_min=60.0, wait_max=120.0, server_dir="")
        base.update(kw)
        return argparse.Namespace(**base)

    def test_list_mode_defaults_out_dir_to_list_folder(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "例文" / "2026-12-23"
            folder.mkdir(parents=True)
            lst = folder / "小程序风.txt"
            original = "1、找想见他要预约，那就不见了\n2、找心软有期，爱你到此\n"
            lst.write_bytes(original.encode("utf-8"))
            titles, targets, out_dir, list_path = book_batch._prepare(self._ns(list_file=str(lst)))
            self.assertEqual(titles, ["想见他要预约，那就不见了", "心软有期，爱你到此"])
            self.assertEqual(out_dir, folder.resolve())
            self.assertEqual(list_path, lst.resolve())
            self.assertEqual(targets[0], folder.resolve() / "想见他要预约，那就不见了.txt")
            self.assertEqual(targets[1].name, "心软有期，爱你到此.txt")
            self.assertEqual(lst.read_bytes(), original.encode("utf-8"))

    def test_out_dir_override(self):
        with tempfile.TemporaryDirectory() as td:
            lst = Path(td) / "list.txt"
            lst.write_text("1、找甲\n", encoding="utf-8")
            out = Path(td) / "新目录" / "子目录"
            titles, targets, out_dir, _ = book_batch._prepare(self._ns(list_file=str(lst), out_dir=str(out)))
            self.assertEqual(out_dir, out.resolve())
            self.assertTrue(out_dir.is_dir())
            self.assertEqual(targets[0], out.resolve() / "甲.txt")

    def test_book_mode_multiple_titles_and_out_dir_required(self):
        with tempfile.TemporaryDirectory() as td:
            problems = book_batch._validate(self._ns(book=["甲书"], out_dir=""))
            self.assertTrue(any("--out-dir" in p for p in problems))
            titles, targets, out_dir, list_path = book_batch._prepare(
                self._ns(book=["《甲书》", "乙书", "甲书"], out_dir=td))
            self.assertEqual(titles, ["甲书", "乙书"])
            self.assertIsNone(list_path)
            self.assertEqual([t.name for t in targets], ["甲书.txt", "乙书.txt"])

    def test_missing_list_file(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(FlowError) as cm:
                book_batch._prepare(self._ns(list_file=str(Path(td) / "nope.txt")))
            self.assertEqual(cm.exception.code, "list_unreadable")

    def test_filename_collision_reported(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(FlowError) as cm:
                book_batch._prepare(self._ns(book=["A/B", "A:B"], out_dir=td))
            self.assertEqual(cm.exception.code, "filename_collision")

    def test_wait_args_validation(self):
        self.assertEqual(book_batch._validate(self._ns(list_file="x.txt")), [])
        self.assertTrue(book_batch._validate(self._ns(list_file="x.txt", wait_min=130, wait_max=120)))
        self.assertTrue(book_batch._validate(self._ns(list_file="x.txt", wait_min=-1)))


class BatchTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.out = Path(self._td.name)

    def tearDown(self):
        self._td.cleanup()

    def _targets(self, n):
        return [self.out / f"book{n_i}.txt" for n_i in range(1, n + 1)]

    async def _run(self, titles, outcomes, *, downloader=None, existing=None):
        events = []
        seq = list(outcomes)

        async def fake_flow(client, **kw):
            events.append(("flow", kw["book_arg"], kw["group_arg"]))
            item = seq.pop(0)
            if isinstance(item, BaseException):
                raise item
            return dict(item)

        async def fake_sleep(secs):
            events.append(("sleep", secs))

        def fake_download(url, target):
            events.append(("download", url, Path(target).name))
            if downloader is not None:
                return downloader(url, Path(target))
            data = SAMPLE_PAYLOAD
            Path(target).write_bytes(data)
            return len(data)

        targets = self._targets(len(titles))
        for i, content in (existing or {}).items():
            targets[i].write_bytes(content)
        res = await book_batch.run_batch(
            object(), group="何以解忧唯有富", titles=list(titles), targets=targets, out_dir=self.out,
            wait_min=60.0, wait_max=120.0, sleep=fake_sleep, downloader=fake_download, flow_runner=fake_flow,
            gap_min=0, gap_max=0,
        )
        self.assertEqual(seq, [], "fake flow outcomes not all consumed")
        return res, events, targets

    async def test_downloads_immediately_then_waits_between_books(self):
        titles = ["甲书", "乙书", "丙书"]
        outcomes = [{"ok": True, "outcome": "download_link", "url": f"https://example.test/{i}", "group": "真实群标题"}
                    for i in range(3)]
        res, events, targets = await self._run(titles, outcomes)
        kinds = [e[0] for e in events]
        self.assertEqual(kinds, ["flow", "download", "sleep", "flow", "download", "sleep", "flow", "download"])
        self.assertEqual([e[1] for e in events if e[0] == "flow"], titles)
        sleeps = [e[1] for e in events if e[0] == "sleep"]
        self.assertEqual(len(sleeps), 2)
        for s in sleeps:
            self.assertGreaterEqual(s, 60.0)
            self.assertLessEqual(s, 120.0)
        # 每次下载紧跟在 flow 之后、且发生在 sleep 之前
        dl = [e for e in events if e[0] == "download"]
        self.assertEqual([e[1] for e in dl], ["https://example.test/0", "https://example.test/1", "https://example.test/2"])
        for t in targets:
            self.assertEqual(t.read_bytes(), SAMPLE_PAYLOAD)
        self.assertTrue(res["ok"])
        self.assertEqual(res["outcome"], "completed")
        self.assertEqual(res["group"], "真实群标题")
        self.assertEqual((res["total"], res["downloaded"], res["skipped_exists"], res["searched"], res["failed"]),
                         (3, 3, 0, 3, 0))
        self.assertEqual([r["status"] for r in res["results"]], ["downloaded"] * 3)
        self.assertEqual(res["results"][0]["bytes"], len(SAMPLE_PAYLOAD))
        self.assertEqual(res["results"][1]["saved_path"], str(targets[1]))

    async def test_existing_files_skipped_without_flow_or_wait(self):
        titles = ["已存在", "新书", "也已有"]
        res, events, targets = await self._run(
            titles, [{"ok": True, "outcome": "download_link", "url": "https://example.test/new", "group": "G"}],
            existing={0: b"old-content", 2: b"older"},
        )
        self.assertEqual([e[0] for e in events], ["flow", "download"])
        self.assertEqual(events[0][1], "新书")
        self.assertEqual(targets[0].read_bytes(), b"old-content")
        self.assertEqual(targets[2].read_bytes(), b"older")
        self.assertTrue(res["ok"])
        self.assertEqual([r["status"] for r in res["results"]], ["skipped_exists", "downloaded", "skipped_exists"])
        self.assertEqual((res["downloaded"], res["skipped_exists"], res["searched"], res["failed"]), (1, 2, 1, 0))
        self.assertEqual(res["results"][0]["bytes"], len(b"old-content"))

    async def test_per_book_failures_continue_with_wait(self):
        titles = ["无", "超时", "怪回复", "链失败", "好"]
        outcomes = [
            {"ok": True, "outcome": "not_found", "stage": "list", "reply": {"sender": "bot", "text": "@云容 暂无匹配资源"}, "group": "G"},
            {"ok": True, "outcome": "timeout", "stage": "list", "timeout_sec": 180.0, "group": "G"},
            {"ok": True, "outcome": "unrecognized_reply", "stage": "list", "reply": {"sender": "bot", "text": "@云容 奇怪的话"}, "group": "G"},
            {"ok": True, "outcome": "download_link", "url": "https://example.test/bad", "group": "G"},
            {"ok": True, "outcome": "download_link", "url": "https://example.test/good", "group": "G"},
        ]

        def dl(url, target):
            if url.endswith("/bad"):
                raise book_batch.DownloadError("HTTP 403 Forbidden")
            data = b"good bytes"
            target.write_bytes(data)
            return len(data)

        res, events, targets = await self._run(titles, outcomes, downloader=dl)
        flows = [e[1] for e in events if e[0] == "flow"]
        self.assertEqual(flows, titles)
        self.assertEqual(len([e for e in events if e[0] == "sleep"]), 4)
        self.assertEqual([r["status"] for r in res["results"]],
                         ["not_found", "timeout", "unrecognized_reply", "download_failed", "downloaded"])
        self.assertEqual(res["results"][0]["reply"]["text"], "@云容 暂无匹配资源")
        self.assertEqual(res["results"][1]["timeout_sec"], 180.0)
        self.assertEqual(res["results"][3]["error"]["code"], "download_failed")
        self.assertIn("403", res["results"][3]["error"]["message"])
        self.assertFalse(targets[3].exists())
        self.assertEqual(targets[4].read_bytes(), b"good bytes")
        self.assertFalse(res["ok"])
        self.assertEqual(res["outcome"], "completed")
        self.assertEqual((res["downloaded"], res["failed"], res["searched"], res["not_attempted"]), (1, 4, 5, 0))

    async def test_systemic_error_aborts_and_marks_remaining(self):
        titles = ["一", "二", "三", "四"]
        outcomes = [
            {"ok": True, "outcome": "download_link", "url": "https://example.test/one", "group": "G"},
            FlowError("send_failed", "发送未成功：白名单拦截"),
        ]
        res, events, targets = await self._run(titles, outcomes)
        self.assertEqual([e[0] for e in events], ["flow", "download", "sleep", "flow"])
        self.assertEqual(len([e for e in events if e[0] == "sleep"]), 1)
        self.assertEqual([r["status"] for r in res["results"]],
                         ["downloaded", "error", "not_attempted", "not_attempted"])
        self.assertEqual(res["results"][1]["error"]["code"], "send_failed")
        self.assertEqual([r["book"] for r in res["results"][2:]], ["三", "四"])
        self.assertFalse(res["ok"])
        self.assertEqual(res["outcome"], "aborted")
        self.assertEqual(res["error"]["code"], "send_failed")
        self.assertEqual(res["aborted_at"], 2)
        self.assertEqual((res["downloaded"], res["failed"], res["searched"], res["not_attempted"]), (1, 1, 2, 2))
        self.assertFalse(targets[2].exists())
        self.assertFalse(targets[3].exists())

    async def test_download_of_python_error_counts_as_download_failed(self):
        titles = ["甲"]
        outcomes = [{"ok": True, "outcome": "download_link", "url": "https://example.test/x", "group": "G"}]

        def dl(url, target):
            raise OSError("disk full")

        res, events, _ = await self._run(titles, outcomes, downloader=dl)
        self.assertEqual(res["results"][0]["status"], "download_failed")
        self.assertIn("OSError", res["results"][0]["error"]["message"])
        self.assertEqual((res["downloaded"], res["failed"]), (0, 1))

    async def test_single_book_no_wait(self):
        res, events, _ = await self._run(
            ["独一本"], [{"ok": True, "outcome": "not_found", "stage": "list", "group": "G"}])
        self.assertEqual([e[0] for e in events], ["flow"])
        self.assertFalse(res["ok"])
        self.assertEqual(res["outcome"], "completed")
        self.assertEqual(res["failed"], 1)


if __name__ == "__main__":
    unittest.main()
