# -*- coding: utf-8 -*-
"""MCP 服务：把微信操作暴露成 agent 可调用的工具。

工具列表
--------
wechat_status        连接与账号状态（含当前白名单）
wechat_list_sessions 最近会话列表
wechat_get_messages  读取某个会话的消息
wechat_send_text     发文本
wechat_send_file     发文件
wechat_send_image    发图片

安全约定
--------
* 发送类工具只允许发往配置里的白名单（默认仅"文件传输助手"），除非显式开启 allow_any。
* 每次发送都写审计日志（%LOCALAPPDATA%\\dsh-wechat\\logs\\audit.jsonl）。
* 全局单实例锁：同一时刻只有一个操作占用微信窗口和剪贴板。
"""
from __future__ import annotations

import json
import sys

from mcp.server.mcpserver import MCPServer

from .config import CONFIG_HINT, is_allowed, load_config
from .bridge import BridgeError, run

mcp = MCPServer(
    name="dsh-wechat",
    instructions=(
        "本机微信桌面客户端的操作工具。发送消息时会抢占前台窗口与剪贴板，"
        "执行期间用户不应操作键盘鼠标；只允许发往白名单会话。"
    ),
)


def _ok(data) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


def _fail(code: str, message: str, hint: str | None = None) -> str:
    body = {"ok": False, "error": {"code": code, "message": message}}
    if hint:
        body["error"]["hint"] = hint
    return json.dumps(body, ensure_ascii=False, indent=2)


def _guard(target: str) -> str | None:
    cfg = load_config()
    if not is_allowed(target, cfg):
        return _fail(
            "blocked_target",
            "目标「%s」不在白名单内，已拒绝发送。" % target,
            "如需放开，把会话名加进 allowlist：" + CONFIG_HINT,
        )
    return None


@mcp.tool(description="查看微信连接状态：登录账号、当前窗口、库版本与发送白名单。排查问题先调这个。")
def wechat_status() -> str:
    try:
        result = run("status")
    except BridgeError as e:
        return _fail(e.code, str(e), "确认微信已登录、窗口未最小化")
    cfg = load_config()
    data = result.get("data", {})
    data["allowlist"] = cfg.get("allowlist", [])
    data["allow_any"] = bool(cfg.get("allow_any"))
    data["verify_by_default"] = bool(cfg.get("verify_by_default"))
    data["ok"] = True
    return _ok(data)


@mcp.tool(description="列出最近会话（名称、摘要、未读数）。用于确认目标会话的准确名字。")
def wechat_list_sessions(limit: int = 20) -> str:
    try:
        result = run("list_sessions", limit=max(1, min(int(limit), 100)))
    except BridgeError as e:
        return _fail(e.code, str(e))
    return _ok(result.get("data", {}))


@mcp.tool(description="读取指定会话的最近消息，按时间正序返回。chat 必须是会话名称，例如「文件传输助手」。")
def wechat_get_messages(chat: str, limit: int = 20) -> str:
    if not (chat or "").strip():
        return _fail("bad_argument", "chat 不能为空")
    try:
        result = run("get_messages", chat=chat.strip(), limit=max(1, min(int(limit), 200)))
    except BridgeError as e:
        return _fail(e.code, str(e), "用 wechat_list_sessions 确认会话名")
    return _ok(result.get("data", {}))


def _send(cmd: str, target: str, **params) -> str:
    blocked = _guard(target)
    if blocked:
        return blocked
    cfg = load_config()
    verify = params.pop("verify", None)
    if verify is None:
        verify = bool(cfg.get("verify_by_default"))
    max_chars = int(cfg.get("max_text_chars") or 2000)
    if cmd == "send_text" and len(params.get("text") or "") > max_chars:
        return _fail("text_too_long", "文本超过 %d 字符上限" % max_chars)
    try:
        result = run(cmd, to=target.strip(), verify=bool(verify), **params)
    except BridgeError as e:
        hint = "用 wechat_list_sessions 确认会话名；确认微信窗口未被最小化" if e.code == "TypeError" else None
        return _fail(e.code, str(e), hint)
    data = result.get("data", {})
    data["ok"] = True
    data["elapsed_ms"] = result.get("elapsed_ms")
    return _ok(data)


@mcp.tool(description="发送文本消息。to 为会话名（须在白名单内）；verify=True 时回读数据库确认落地。")
def wechat_send_text(to: str, text: str, verify: bool | None = None) -> str:
    if not (to or "").strip():
        return _fail("bad_argument", "to 不能为空")
    if not (text or "").strip():
        return _fail("bad_argument", "text 不能为空")
    return _send("send_text", to, text=text)


@mcp.tool(description="发送文件（任意类型）。path 为绝对路径，体积受配置上限约束。")
def wechat_send_file(to: str, path: str, verify: bool | None = None) -> str:
    if not (to or "").strip():
        return _fail("bad_argument", "to 不能为空")
    return _send("send_file", to, path=path)


@mcp.tool(description="发送图片。path 为绝对路径的图片文件（png/jpg/gif 等）。")
def wechat_send_image(to: str, path: str, verify: bool | None = None) -> str:
    if not (to or "").strip():
        return _fail("bad_argument", "to 不能为空")
    return _send("send_image", to, path=path)


# ============================================================ Plus 追加工具
# 原版以上六个工具保持原样；下面三个是追加的新接口（实现见 plus.py / worker 的 plus_* 命令）。


def _plus_int(value, lo: int, hi: int, default: int) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = default
    return max(lo, min(n, hi))


def _plus_float(value, lo: float, hi: float, default: float) -> float:
    try:
        f = float(value)
    except (TypeError, ValueError):
        f = default
    return max(lo, min(f, hi))


def _plus_filter_params(sender, contains, since_ts) -> dict:
    params: dict = {}
    if sender and sender.strip():
        params["sender"] = sender.strip()
    if contains:
        params["contains"] = contains
    if since_ts is not None and since_ts != "":
        params["since_ts"] = int(since_ts)
    return params


@mcp.tool(
    description=(
        "列出最近会话（真实会话标题 title、摘要、未读数、最后时间）。title 取库里联系人的备注/昵称（群聊为群名），"
        "用于确认目标会话的准确名字；limit 1-100，默认 20。返回 {count, chats[{title, username, summary, unread, last_time, ts}]}。"
        "这是追加接口；原版 wechat_list_sessions 的行为不变。"
    )
)
def wechat_list_chats(limit: int = 20) -> str:
    try:
        result = run("plus_list_chats", limit=_plus_int(limit, 1, 100, 20))
    except BridgeError as e:
        return _fail(e.code, str(e))
    return _ok(result.get("data", {}))


@mcp.tool(
    description=(
        "按会话名读取最近消息（最多 50 条），只读本地消息库、不切换微信窗口，按时间正序返回，过滤在服务端完成、只回传命中的消息。"
        "chat=会话名（用 wechat_list_chats 确认真实群名/备注）；limit=1-50，默认 20；"
        "sender=发送者显示名，完全相等；contains=正文包含的子串，区分大小写（如 \"@昵称\"）；"
        "since_ts=Unix 时间戳（秒），只保留 ts>=该值的消息。命中超过 limit 取最新 N 条。"
        "返回 {chat, count, messages[{id, type, type_label, text, sender, is_self, time, ts}]}，群消息正文已去掉 wxid 前缀。"
    )
)
def wechat_read_messages(
    chat: str,
    limit: int = 20,
    sender: str | None = None,
    contains: str | None = None,
    since_ts: int | None = None,
) -> str:
    if not (chat or "").strip():
        return _fail("bad_argument", "chat 不能为空")
    try:
        params = _plus_filter_params(sender, contains, since_ts)
    except (TypeError, ValueError):
        return _fail("bad_argument", "since_ts 必须是 Unix 时间戳（整数秒）")
    try:
        result = run(
            "plus_read_messages", chat=chat.strip(), limit=_plus_int(limit, 1, 50, 20), **params
        )
    except BridgeError as e:
        return _fail(e.code, str(e), "用 wechat_list_chats 确认会话名")
    return _ok(result.get("data", {}))


@mcp.tool(
    description=(
        "等待指定会话里符合条件的消息，拿到第一批匹配就返回（也可只回看、不回等）。"
        "chat=会话名（用 wechat_list_chats 确认真实群名/备注）；sender=发送者显示名，完全相等；"
        "contains=正文包含的子串，区分大小写（如 \"@昵称\"）；"
        "since_ts=Unix 时间戳（秒）：给了就先回看该时间及之后已存在的消息，没有匹配再继续等新消息；不给则只等调用之后到达的新消息。"
        "timeout_sec=最多等几秒（1-300，默认 60）；poll_sec=轮询间隔秒（0.3-10，默认 1）；limit=1-50 默认 20，取最新 N 条。"
        "等待期间占用微信操作锁，其他微信工具要排队。返回 {ok, chat, found, timed_out, messages, waited_ms, elapsed_ms}。"
    )
)
def wechat_wait_messages(
    chat: str,
    sender: str | None = None,
    contains: str | None = None,
    since_ts: int | None = None,
    timeout_sec: float = 60,
    poll_sec: float = 1.0,
    limit: int = 20,
) -> str:
    if not (chat or "").strip():
        return _fail("bad_argument", "chat 不能为空")
    try:
        params = _plus_filter_params(sender, contains, since_ts)
    except (TypeError, ValueError):
        return _fail("bad_argument", "since_ts 必须是 Unix 时间戳（整数秒）")
    timeout = _plus_float(timeout_sec, 1.0, 300.0, 60.0)
    interval = _plus_float(poll_sec, 0.3, 10.0, 1.0)
    try:
        result = run(
            "plus_wait_messages",
            timeout=timeout + 45,
            chat=chat.strip(),
            timeout_sec=timeout,
            poll_sec=interval,
            limit=_plus_int(limit, 1, 50, 20),
            **params,
        )
    except BridgeError as e:
        hint = "用 wechat_list_chats 确认会话名；等待期间不要操作微信窗口"
        return _fail(e.code, str(e), hint)
    data = result.get("data", {})
    data["ok"] = True
    data["elapsed_ms"] = result.get("elapsed_ms")
    return _ok(data)


def main() -> None:
    # 协议流走 stdout，业务日志一律 stderr
    print("[dsh-wechat] mcp server starting (stdio)", file=sys.stderr)
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()