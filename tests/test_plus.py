# -*- coding: utf-8 -*-
"""Plus 追加接口的离线单测：不需要微信在运行。

运行：  python -m unittest discover -s tests -v
"""
from __future__ import annotations

import asyncio
import inspect
import sys
import unittest
from pathlib import Path
from unittest import mock

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

from wechat_mcp import plus  # noqa: E402
from wechat_mcp.messages import normalize_message  # noqa: E402


class FakeMsg:
    def __init__(self, content="", type="text", is_self=True, sender="我", create_time="1797274104", **kw):
        self.content = content
        self.type = type
        self.is_self = is_self
        self.sender = sender
        self.sender_remark = sender
        self.create_time = create_time
        self.id = kw.get("id", "1")


def _m(msg_id, text, sender, ts, is_self=False):
    return {
        "id": msg_id,
        "type": "text",
        "type_label": "文本",
        "text": text,
        "sender": sender,
        "is_self": is_self,
        "time": plus.fmt_time(ts),
        "ts": ts,
    }


class TestPlusNormalize(unittest.TestCase):
    def test_group_prefix_stripped_only_in_plus(self):
        fake = FakeMsg("wxid_abc123:\n@云容 林晓 您好", sender="客服A", is_self=False, id="9")
        self.assertEqual(plus.normalize_plus_message(fake)["text"], "@云容 林晓 您好")
        # 原版口径不受影响
        self.assertEqual(normalize_message(fake)["text"], "wxid_abc123: @云容 林晓 您好")

    def test_non_text_untouched(self):
        fake = FakeMsg('<?xml version="1.0"?><msg><img length="1"/></msg>', type="image")
        self.assertEqual(plus.normalize_plus_message(fake)["text"], "[图片]")

    def test_prefix_without_newline_not_stripped(self):
        fake = FakeMsg("wxid_abc123: 没有换行", sender="客服A")
        self.assertEqual(plus.normalize_plus_message(fake)["text"], "wxid_abc123: 没有换行")

    def test_other_fields_kept(self):
        fake = FakeMsg("@云容 你好", sender="客服A", is_self=False, id="77")
        nm = plus.normalize_plus_message(fake)
        self.assertEqual(nm["sender"], "客服A")
        self.assertFalse(nm["is_self"])
        self.assertEqual(nm["id"], "77")
        self.assertEqual(nm["type_label"], "文本")
        self.assertTrue(nm["time"])


class TestPlusFilters(unittest.TestCase):
    def setUp(self):
        self.msgs = [
            _m("1", "@云容 第一条", "客服A", 100),
            _m("2", "@云容 第二条", "客服B", 101),
            _m("3", "没有提到", "客服A", 102),
            _m("4", "@云容 第三条", "客服A", 103),
        ]

    def test_sender_exact_and_trim(self):
        got = plus.select_messages(self.msgs, sender=" 客服A ")
        self.assertEqual([m["id"] for m in got], ["1", "3", "4"])
        self.assertEqual(plus.select_messages(self.msgs, sender="客服"), [])

    def test_contains_case_sensitive_substring(self):
        got = plus.select_messages(self.msgs, contains="@云容")
        self.assertEqual([m["id"] for m in got], ["1", "2", "4"])
        self.assertEqual(plus.select_messages(self.msgs, contains="@云容 第三条")[0]["id"], "4")

    def test_since_ts_inclusive(self):
        got = plus.select_messages(self.msgs, since_ts=103)
        self.assertEqual([m["id"] for m in got], ["4"])
        got = plus.select_messages(self.msgs, since_ts=102)
        self.assertEqual([m["id"] for m in got], ["3", "4"])

    def test_combined_filters_and_limit_latest(self):
        got = plus.select_messages(self.msgs, sender="客服A", contains="@云容", limit=1)
        self.assertEqual([m["id"] for m in got], ["4"])
        got = plus.select_messages(self.msgs, since_ts=100, limit=50)
        self.assertEqual([m["id"] for m in got], ["1", "2", "3", "4"])

    def test_seen_records_all_scanned_not_only_matched(self):
        seen = set()
        got = plus.select_messages(self.msgs[:2], contains="@云容", seen=seen)
        self.assertEqual(len(got), 2)
        self.assertEqual(len(seen), 2)
        got = plus.select_messages(self.msgs, contains="@云容", seen=seen)
        self.assertEqual([m["id"] for m in got], ["4"])
        # 不匹配的 3 号也被记进 seen，不会再次参与
        self.assertIn(plus.message_key(self.msgs[2]), seen)

    def test_filters_from_payload(self):
        self.assertEqual(plus.filters_from_payload({}), (None, None, None))
        self.assertEqual(
            plus.filters_from_payload({"sender": " 客服A ", "contains": "@云容", "since_ts": 100}),
            ("客服A", "@云容", 100),
        )
        self.assertEqual(plus.filters_from_payload({"sender": "   ", "contains": "", "since_ts": None}), (None, None, None))
        self.assertEqual(plus.filters_from_payload({"since_ts": "101"})[2], 101)
        with self.assertRaises(ValueError):
            plus.filters_from_payload({"since_ts": "abc"})


class FakeDB:
    def __init__(self, names=None, by_nick=None):
        self.names = names or {}
        self.by_nick = by_nick or {}

    def get_nickname(self, username):
        if username not in self.names:
            raise KeyError(username)
        return self.names[username]

    def username_by_nickname(self, nick):
        return self.by_nick.get(nick)


class FakeSession:
    def __init__(self, username="", name="", summary="", unread=0, last_time=""):
        self.username = username
        self.name = name
        self.summary = summary
        self.unread = unread
        self.last_time = last_time


class FakeWx:
    def __init__(self, db=None, sessions=None):
        self._db = db
        self._sessions = sessions or []

    def GetSession(self):
        return list(self._sessions)


class TestSessionTitleAndResolve(unittest.TestCase):
    def test_title_prefers_db_nickname(self):
        db = FakeDB({"123@chatroom": "项目群"})
        self.assertEqual(plus.session_title(db, "123@chatroom", "最后发言人"), "项目群")

    def test_title_fallback_when_db_empty_or_same_as_username(self):
        self.assertEqual(plus.session_title(FakeDB({}), "u1", "fallback"), "fallback")
        self.assertEqual(plus.session_title(FakeDB({"u1": "u1"}), "u1", "fallback"), "fallback")
        self.assertEqual(plus.session_title(FakeDB({"u1": "张三"}), "u1", "fallback"), "张三")
        self.assertEqual(plus.session_title(None, "u1", "fallback"), "fallback")

    def test_resolve_by_contact_table_first(self):
        wx = FakeWx(FakeDB(by_nick={"客服小助手": "wxid_kf"}))
        self.assertEqual(plus.resolve_chat_wxid(wx, "客服小助手"), "wxid_kf")

    def test_resolve_filehelper(self):
        self.assertEqual(plus.resolve_chat_wxid(FakeWx(FakeDB()), "文件传输助手"), "filehelper")
        self.assertEqual(plus.resolve_chat_wxid(FakeWx(FakeDB()), "filehelper"), "filehelper")

    def test_resolve_by_session_title(self):
        db = FakeDB({"123@chatroom": "项目群"}, by_nick={})
        wx = FakeWx(db, [FakeSession("gh_1", "_$_CUSTOM_1:gh_1"), FakeSession("123@chatroom", "最后发言人")])
        self.assertEqual(plus.resolve_chat_wxid(wx, "项目群"), "123@chatroom")

    def test_resolve_unknown_returns_input(self):
        wx = FakeWx(FakeDB(), [FakeSession("u1", "张三")])
        self.assertEqual(plus.resolve_chat_wxid(wx, "不存在"), "不存在")


class TestWorkerCommands(unittest.TestCase):
    def test_list_chats_uses_real_title(self):
        db = FakeDB({"123@chatroom": "项目群"}, by_nick={"小王": "wxid_w"})
        sessions = [
            FakeSession("123@chatroom", "最后发言人", "摘要  A", 2, "1797274104"),
            FakeSession("wxid_w", "小王", "你好", 0, "1797274204"),
        ]
        wx = FakeWx(db, sessions)
        with mock.patch.object(plus, "_wx", return_value=(None, wx)):
            out = plus.cmd_plus_list_chats({"limit": 20})
        self.assertEqual(out["count"], 2)
        self.assertEqual([c["title"] for c in out["chats"]], ["项目群", "小王"])
        first = out["chats"][0]
        self.assertEqual(
            set(first), {"title", "username", "summary", "unread", "last_time", "ts"}
        )
        self.assertEqual(first["username"], "123@chatroom")
        self.assertEqual(first["unread"], 2)
        self.assertEqual(first["ts"], 1797274104)
        self.assertEqual(first["summary"], "摘要 A")
        self.assertTrue(first["last_time"])

    def test_list_chats_limit_clamped(self):
        sessions = [FakeSession("u%d" % i, "n%d" % i) for i in range(5)]
        wx = FakeWx(FakeDB(), sessions)
        with mock.patch.object(plus, "_wx", return_value=(None, wx)):
            out = plus.cmd_plus_list_chats({"limit": 0})
        self.assertEqual(out["count"], 1)
        self.assertIn("chats", out)
        self.assertNotIn("sessions", out)

    def test_read_messages_filters_server_side(self):
        data = [
            _m("1", "@云容 第一条", "客服A", 100),
            _m("2", "@云容 第二条", "客服B", 101),
            _m("3", "@云容 第三条", "客服A", 103),
        ]
        wx = FakeWx(FakeDB())
        with mock.patch.object(plus, "_wx", return_value=(None, wx)), mock.patch.object(
            plus, "resolve_chat_wxid", return_value="123@chatroom"
        ), mock.patch.object(plus, "recent_messages", return_value=data) as recent:
            out = plus.cmd_plus_read_messages(
                {"chat": "项目群", "limit": 1, "sender": "客服A", "contains": "@云容", "since_ts": 100}
            )
        recent.assert_called_once_with(wx, "123@chatroom")
        self.assertEqual(out["chat"], "项目群")
        self.assertEqual(out["count"], 1)
        self.assertEqual([m["id"] for m in out["messages"]], ["3"])
        self.assertEqual(
            set(out["messages"][0]),
            {"id", "type", "type_label", "text", "sender", "is_self", "time", "ts"},
        )

    def test_read_messages_requires_chat_key(self):
        with mock.patch.object(plus, "_wx", return_value=(None, FakeWx(FakeDB()))):
            with self.assertRaises(KeyError):
                plus.cmd_plus_read_messages({"limit": 5})

    def test_wait_returns_existing_match_when_since_given(self):
        data = [_m("1", "旧的", "客服A", 100), _m("2", "@云容 在的", "客服A", 105)]
        wx = FakeWx(FakeDB())
        with mock.patch.object(plus, "_wx", return_value=(None, wx)), mock.patch.object(
            plus, "resolve_chat_wxid", return_value="123@chatroom"
        ), mock.patch.object(plus, "recent_messages", return_value=data):
            out = plus.cmd_plus_wait_messages(
                {"chat": "项目群", "sender": "客服A", "contains": "@云容", "since_ts": 100, "timeout_sec": 1}
            )
        self.assertTrue(out["found"])
        self.assertFalse(out["timed_out"])
        self.assertEqual([m["id"] for m in out["messages"]], ["2"])
        self.assertGreaterEqual(out["waited_ms"], 0)

    def test_wait_times_out_without_match(self):
        data = [_m("1", "无关消息", "客服A", int(plus.time.time()))]
        wx = FakeWx(FakeDB())
        with mock.patch.object(plus, "_wx", return_value=(None, wx)), mock.patch.object(
            plus, "resolve_chat_wxid", return_value="123@chatroom"
        ), mock.patch.object(plus, "recent_messages", return_value=data):
            out = plus.cmd_plus_wait_messages(
                {"chat": "项目群", "contains": "@云容", "timeout_sec": 1, "poll_sec": 0.3}
            )
        self.assertFalse(out["found"])
        self.assertTrue(out["timed_out"])
        self.assertEqual(out["messages"], [])
        self.assertGreaterEqual(out["waited_ms"], 1000)

    def test_wait_without_since_only_returns_new_arrivals(self):
        now = int(plus.time.time())
        old = [_m("1", "@云容 旧消息", "客服A", now - 5)]
        later = old + [_m("2", "@云容 新消息", "客服A", now + 1)]
        wx = FakeWx(FakeDB())
        with mock.patch.object(plus, "_wx", return_value=(None, wx)), mock.patch.object(
            plus, "resolve_chat_wxid", return_value="123@chatroom"
        ), mock.patch.object(plus, "recent_messages", side_effect=[old, later]):
            out = plus.cmd_plus_wait_messages(
                {"chat": "项目群", "contains": "@云容", "timeout_sec": 3, "poll_sec": 0.3}
            )
        self.assertTrue(out["found"])
        self.assertEqual([m["id"] for m in out["messages"]], ["2"])

    def test_wait_read_error_then_timeout_reports_last_error(self):
        wx = FakeWx(FakeDB())
        with mock.patch.object(plus, "_wx", return_value=(None, wx)), mock.patch.object(
            plus, "resolve_chat_wxid", return_value="123@chatroom"
        ), mock.patch.object(plus, "recent_messages", side_effect=RuntimeError("db locked")):
            out = plus.cmd_plus_wait_messages(
                {"chat": "项目群", "since_ts": 100, "timeout_sec": 1, "poll_sec": 0.5}
            )
        self.assertFalse(out["found"])
        self.assertTrue(out["timed_out"])
        self.assertIn("db locked", out["last_error"])


class TestPlusMcpSurface(unittest.TestCase):
    def test_new_tools_registered_alongside_originals(self):
        from wechat_mcp.server import mcp

        names = {t.name for t in asyncio.run(mcp.list_tools())}
        expected = {
            "wechat_status",
            "wechat_list_sessions",
            "wechat_get_messages",
            "wechat_send_text",
            "wechat_send_file",
            "wechat_send_image",
            "wechat_list_chats",
            "wechat_read_messages",
            "wechat_wait_messages",
        }
        self.assertTrue(expected.issubset(names), names)

    def test_original_tool_signatures_unchanged(self):
        from wechat_mcp import server

        self.assertEqual(list(inspect.signature(server.wechat_list_sessions).parameters), ["limit"])
        self.assertEqual(list(inspect.signature(server.wechat_get_messages).parameters), ["chat", "limit"])
        self.assertEqual(
            list(inspect.signature(server.wechat_send_text).parameters), ["to", "text", "verify"]
        )
        self.assertEqual(
            list(inspect.signature(server.wechat_send_file).parameters), ["to", "path", "verify"]
        )
        self.assertEqual(
            list(inspect.signature(server.wechat_send_image).parameters), ["to", "path", "verify"]
        )
        self.assertEqual(list(inspect.signature(server.wechat_status).parameters), [])

    def test_new_tool_signatures(self):
        from wechat_mcp import server

        self.assertEqual(list(inspect.signature(server.wechat_list_chats).parameters), ["limit"])
        self.assertEqual(
            list(inspect.signature(server.wechat_read_messages).parameters),
            ["chat", "limit", "sender", "contains", "since_ts"],
        )
        self.assertEqual(
            list(inspect.signature(server.wechat_wait_messages).parameters),
            ["chat", "sender", "contains", "since_ts", "timeout_sec", "poll_sec", "limit"],
        )

    def test_new_tools_validate_arguments_before_touching_worker(self):
        from wechat_mcp import server

        with mock.patch.object(server, "run") as run:
            self.assertIn("bad_argument", server.wechat_read_messages("  "))
            self.assertIn("bad_argument", server.wechat_wait_messages(""))
            self.assertIn("bad_argument", server.wechat_read_messages("项目群", since_ts="abc"))
            self.assertIn("bad_argument", server.wechat_wait_messages("项目群", since_ts="abc"))
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
