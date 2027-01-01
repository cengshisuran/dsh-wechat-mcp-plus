# -*- coding: utf-8 -*-
"""Plus 接口：追加的只读工具，不改动原版工具与 messages.py 的任何行为。

三个工具
--------
wechat_list_chats     列会话，title 取库里的真实会话名（群名/备注）
wechat_read_messages  按会话名直接读库（不切窗口），服务端按 sender/contains/since_ts 过滤
wechat_wait_messages  回看或等待符合条件的消息

纯过滤逻辑（normalize_plus_message / msg_matches / select_messages）不依赖 wechatauto，可离线单测。
"""
from __future__ import annotations

import re
import time

from .messages import clean, fmt_time, normalize_message, to_int

# 群消息原文形如 "wxid_xxx:\n正文"；仅 Plus 工具去掉这层前缀，原版 normalize_message 不动。
_GROUP_SENDER_PREFIX = re.compile(r"^wxid_[0-9a-zA-Z_]+:\s*\n")

MAX_RECENT = 50


# ------------------------------------------------------------ 纯逻辑（可单测）


def normalize_plus_message(m) -> dict:
    """先走原版 normalize_message，仅对 text 类型额外去掉群消息的 wxid 前缀。"""
    msg = normalize_message(m)
    if msg.get("type") == "text":
        raw = str(getattr(m, "content", "") or "")
        stripped = _GROUP_SENDER_PREFIX.sub("", raw, count=1)
        if stripped != raw:
            msg["text"] = clean(stripped, 1000)
    return msg


def message_key(m: dict) -> tuple:
    return (m.get("id", ""), m.get("ts", 0), m.get("sender", ""), m.get("text", ""))


def msg_matches(
    m: dict,
    sender: str | None = None,
    contains: str | None = None,
    since_ts: int | None = None,
) -> bool:
    if since_ts is not None and int(m.get("ts") or 0) < int(since_ts):
        return False
    if sender and str(m.get("sender") or "").strip() != sender.strip():
        return False
    if contains and contains not in str(m.get("text") or ""):
        return False
    return True


def select_messages(
    messages: list,
    sender: str | None = None,
    contains: str | None = None,
    since_ts: int | None = None,
    seen: set | None = None,
    limit: int | None = None,
) -> list:
    """按条件过滤已归一化、按时间正序的消息；limit 取最新 N 条，保持正序。

    seen 原地更新：调用后里面会多出本次扫到的全部消息键（不论是否匹配）。
    """
    out = []
    for m in messages:
        key = message_key(m)
        if seen is not None:
            if key in seen:
                continue
            seen.add(key)
        if msg_matches(m, sender=sender, contains=contains, since_ts=since_ts):
            out.append(m)
    if limit is not None and limit > 0:
        out = out[-limit:]
    return out


def filters_from_payload(payload: dict) -> tuple:
    """payload → (sender, contains, since_ts)。空串视为不过滤；since_ts 非法时抛 ValueError。"""
    sender = str(payload.get("sender") or "").strip() or None
    contains = str(payload.get("contains") or "") or None
    since = payload.get("since_ts")
    since_ts = int(since) if since not in (None, "") else None
    return sender, contains, since_ts


def _number(payload: dict, key: str, default: float, lo: float, hi: float) -> float:
    v = payload.get(key)
    try:
        f = float(default if v in (None, "") else v)
    except (TypeError, ValueError):
        f = float(default)
    return max(lo, min(f, hi))


# ------------------------------------------------------------ 读库（需要 wechatauto）


def _wx():
    import wechatauto as w

    return w, w.WeChat()


def session_title(db, username: str, fallback: str) -> str:
    """会话标题：库里联系人的备注/昵称（群聊为群名）；查不到才退回会话摘要给的名字。"""
    if db is None or not username:
        return fallback
    try:
        title = str(db.get_nickname(username) or "")
    except Exception:
        title = ""
    return title if title and title != username else fallback


def resolve_chat_wxid(wx, chat: str) -> str:
    """会话名 → wxid/username：先查联系人表精确匹配，再遍历会话列表的会话标题。"""
    db = getattr(wx, "_db", None)
    if db is not None:
        try:
            wxid = db.username_by_nickname(chat)
        except Exception:
            wxid = None
        if wxid:
            return wxid
    if chat in ("文件传输助手", "filehelper"):
        return "filehelper"
    if db is not None:
        try:
            for s in wx.GetSession():
                username = str(getattr(s, "username", "") or "")
                if not username:
                    continue
                title = session_title(db, username, str(getattr(s, "name", "") or ""))
                if title == chat or username == chat:
                    return username
        except Exception:
            pass
    return chat


def recent_messages(wx, wxid: str) -> list:
    """指定会话最近最多 50 条消息，按时间正序；只读库，不切界面。"""
    import wechatauto.wx as wxm

    db = wx._db
    rows = db.get_messages(wxid, limit=MAX_RECENT) or []
    self_wxid = str((db.get_self_info() or {}).get("username") or "")
    holder = wxm._AllMessageChat(wxid, db=db)
    msgs = [normalize_plus_message(wxm._db_row_to_message(r, holder, self_wxid, db)) for r in rows]
    msgs.reverse()
    return msgs


# ------------------------------------------------------------ worker 命令


def cmd_plus_list_chats(payload: dict) -> dict:
    _, wx = _wx()
    limit = int(_number(payload, "limit", 20, 1, 100))
    db = getattr(wx, "_db", None)
    rows = []
    for s in wx.GetSession()[:limit]:
        last_ts = to_int(getattr(s, "last_time", "") or "")
        try:
            unread = int(getattr(s, "unread", 0) or 0)
        except Exception:
            unread = 0
        username = str(getattr(s, "username", "") or "")
        rows.append(
            {
                "title": session_title(db, username, str(getattr(s, "name", "") or "")),
                "username": username,
                "summary": clean(getattr(s, "summary", ""), 120),
                "unread": unread,
                "last_time": fmt_time(last_ts),
                "ts": last_ts,
            }
        )
    return {"count": len(rows), "chats": rows}


def cmd_plus_read_messages(payload: dict) -> dict:
    _, wx = _wx()
    chat = str(payload["chat"]).strip()
    limit = int(_number(payload, "limit", 20, 1, 50))
    sender, contains, since_ts = filters_from_payload(payload)
    wxid = resolve_chat_wxid(wx, chat)
    matched = select_messages(
        recent_messages(wx, wxid), sender=sender, contains=contains, since_ts=since_ts, limit=limit
    )
    return {"chat": chat, "count": len(matched), "messages": matched}


def cmd_plus_wait_messages(payload: dict) -> dict:
    """since_ts 缺省：只等调用之后到达的新消息；给了：先回看该时间起已有的，无匹配再继续等。"""
    _, wx = _wx()
    chat = str(payload["chat"]).strip()
    sender, contains, since_ts = filters_from_payload(payload)
    timeout = _number(payload, "timeout_sec", 60, 1.0, 300.0)
    interval = _number(payload, "poll_sec", 1.0, 0.3, 10.0)
    limit = int(_number(payload, "limit", 20, 1, 50))
    wxid = resolve_chat_wxid(wx, chat)

    started = time.time()
    deadline = started + timeout
    seen: set = set()
    if since_ts is None:
        since_ts = int(started)
        for m in recent_messages(wx, wxid):
            seen.add(message_key(m))

    matched = []
    last_err = ""
    while True:
        try:
            fresh = select_messages(
                recent_messages(wx, wxid), sender=sender, contains=contains, since_ts=since_ts, seen=seen
            )
            last_err = ""
        except Exception as e:  # 读库瞬断不终止等待，超时时把最后原因带出去
            fresh = []
            last_err = "%s: %s" % (type(e).__name__, e)
        if fresh:
            matched.extend(fresh)
            break
        if time.time() >= deadline:
            break
        time.sleep(interval)

    matched = matched[-limit:]
    found = bool(matched)
    out = {
        "chat": chat,
        "found": found,
        "timed_out": not found,
        "messages": matched,
        "waited_ms": int((time.time() - started) * 1000),
    }
    if not found and last_err:
        out["last_error"] = last_err
    return out
