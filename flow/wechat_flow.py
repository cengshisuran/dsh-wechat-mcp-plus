# -*- coding: utf-8 -*-
"""微信客服 @云容 找书流程（业务流程脚本，独立于 MCP 插件）。

经 MCP stdio 调用 dsh-wechat-mcp-plus 的工具：
  发「找+书名」到群里 → 等带 @云容 的回复 →
    含「暂无匹配资源」或「未找到」→ 结束（not_found）；
    含「共为您找到」→ 直接发序号（默认 1）→ 再等带 @云容 的回复 → 有链接就返回 url；
    其他回复 → 停住（unrecognized_reply），不乱发。
不解析条目数、序号、书名、大小、文件名、有效期；原文都在返回的 reply.text 里。
每一次等待各自 3 分钟超时。
各动作之间默认随机等待 1.5–4 秒（--gap-min / --gap-max），避免机械高频节奏。

用法（解释器要用装有 mcp 的那个，见 README.md）：
  python wechat_flow.py --group "何以解忧唯有富" --book "毕业分配工作，男友偷换了我的申请表"
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import re
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

HOME = Path.home()
DEFAULT_REPO = HOME / ".dsh" / "wechat-mcp" / "dsh-wechat-mcp"
DEFAULT_MENTION = "@云容"
DEFAULT_TIMEOUT_SEC = 180.0
DEFAULT_POLL_SEC = 1.0
DEFAULT_PICK = 1
DEFAULT_GAP_MIN_SEC = 1.5
DEFAULT_GAP_MAX_SEC = 4.0
WAIT_GRACE_SEC = 50.0
SEND_TIMEOUT_SEC = 200.0
READ_LIMIT = 50
LIST_LIMIT = 100
WAIT_LIMIT = 20

NOT_FOUND_MARKERS = ("暂无匹配资源", "未找到")
FOUND_MARKER = "共为您找到"
LINK_RE = re.compile(r"链接\s*[:：]\s*(https?://[^\s]+)")


class FlowError(Exception):
    def __init__(self, code: str, message: str, **extra):
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra = extra


# ======================================================================
# 业务规则区：找书
# ======================================================================
def build_request(book: str) -> tuple:
    """书名（去掉首尾空白与成对的《》）→ (规范书名, 发到群里的请求文本)。"""
    b = str(book or "").strip()
    while len(b) >= 2 and b.startswith("《") and b.endswith("》"):
        b = b[1:-1].strip()
    return b, "找" + b


def _is_not_found(text: str) -> bool:
    return any(k in (text or "") for k in NOT_FOUND_MARKERS)


def extract_url(text: str):
    """从回复里取「链接：https://...」的地址；没有返回 None。"""
    m = LINK_RE.search(text or "")
    if not m:
        return None
    return m.group(1).rstrip("。，,、；;！!？?）)】]』」》\"'")


def classify_list_reply(text: str) -> str:
    """列表阶段只看关键词：not_found / found / unknown。"""
    if _is_not_found(text):
        return "not_found"
    if FOUND_MARKER in (text or ""):
        return "found"
    return "unknown"


def classify_link_reply(text: str) -> tuple:
    """链接阶段：有链接 → download_link；说没找到 → not_found；其他 → unknown。"""
    url = extract_url(text)
    if url:
        return "download_link", {"url": url}
    if _is_not_found(text):
        return "not_found", {}
    return "unknown", {}


# ======================================================================
# 流程机器
# ======================================================================
def _log(msg: str) -> None:
    try:
        sys.stderr.write(f"[wechat_flow] {msg}\n")
        sys.stderr.flush()
    except Exception:
        pass


def _strip(s) -> str:
    return str(s or "").strip()


def _now_iso(ts: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


async def _gap(lo: float, hi: float, label: str) -> None:
    """动作之间随机歇一会儿：避免秒发/固定间隔的机械节奏。hi<=0 表示关闭。"""
    if hi <= 0:
        return
    sec = random.uniform(lo, hi) if hi > lo else float(hi)
    _log(f"pause {sec:.2f}s before {label}")
    await asyncio.sleep(sec)


def _reply_view(m: dict) -> dict:
    return {
        "sender": str(m.get("sender") or ""),
        "time": str(m.get("time") or ""),
        "text": str(m.get("text") or ""),
    }


def _failure_detail(data: dict) -> str:
    err = data.get("error")
    if isinstance(err, dict):
        parts = [str(err.get("code") or ""), str(err.get("message") or "")]
        hint = err.get("hint")
        if hint:
            parts.append(str(hint))
        return " ".join(p for p in parts if p) or "未知错误"
    return str(data)[:300]


def message_key(m: dict) -> str:
    mid = m.get("id")
    if mid not in (None, ""):
        return f"id:{mid}"
    return f"k:{m.get('ts')}:{m.get('sender')}:{m.get('text')}"


def _label(c: dict) -> dict:
    return {"title": _strip(c.get("title")), "username": str(c.get("username") or "")}


def resolve_chat(chats: list, wanted: str) -> dict:
    """按用户给的群名在最近会话里定位会话；能容忍库里标题带装饰/前后缀。"""
    wanted = _strip(wanted)
    items = [c for c in chats if isinstance(c, dict)]

    exact = [c for c in items if _strip(c.get("title")) == wanted]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        raise FlowError(
            "group_ambiguous",
            f"有多个会话都叫「{wanted}」，无法确定目标",
            candidates=[_label(c) for c in exact],
        )

    cand = [c for c in items if wanted and wanted in _strip(c.get("title"))]
    if not cand:
        cand = [c for c in items if len(_strip(c.get("title"))) >= 2 and _strip(c.get("title")) in wanted]
    if len(cand) == 1:
        return cand[0]
    if len(cand) > 1:
        rooms = [c for c in cand if str(c.get("username") or "").endswith("@chatroom")]
        if len(rooms) == 1:
            return rooms[0]
        raise FlowError(
            "group_ambiguous",
            f"「{wanted}」匹配到多个会话，请给更准确的群名",
            candidates=[_label(c) for c in cand],
        )
    raise FlowError("group_not_found", f"最近会话里找不到匹配「{wanted}」的群")


class McpClient:
    """对 MCP ClientSession.call_tool 的薄封装：统一超时与 JSON 解析。"""

    def __init__(self, session):
        self.session = session

    async def call(self, tool: str, arguments: dict, *, timeout: float) -> dict:
        try:
            res = await asyncio.wait_for(self.session.call_tool(tool, arguments), timeout=timeout)
        except asyncio.TimeoutError:
            raise FlowError("mcp_timeout", f"调用 {tool} 超时（{timeout:.0f} 秒）")
        except FlowError:
            raise
        except Exception as exc:
            raise FlowError("mcp_error", f"调用 {tool} 失败：{type(exc).__name__}: {exc}")

        content = getattr(res, "content", None) or []
        text = getattr(content[0], "text", "") if content else ""
        is_error = bool(getattr(res, "isError", False))
        try:
            data = json.loads(text)
        except Exception:
            if is_error:
                raise FlowError("mcp_tool_error", f"{tool} 执行失败：{str(text)[:300]}")
            raise FlowError("mcp_bad_response", f"{tool} 返回的不是 JSON：{str(text)[:200]}")
        if not isinstance(data, dict):
            raise FlowError("mcp_bad_response", f"{tool} 返回结构异常")
        if is_error:
            raise FlowError("mcp_tool_error", f"{tool} 执行失败：{str(data.get('message') or data)[:300]}")
        return data


async def _send_text(client: McpClient, title: str, text: str, fail_code: str, extra: dict | None = None) -> dict:
    extra = dict(extra or {})
    try:
        data = await client.call(
            "wechat_send_text",
            {"to": title, "text": text, "verify": True},
            timeout=SEND_TIMEOUT_SEC,
        )
    except FlowError as e:
        raise FlowError(fail_code, f"发送调用出错：{e.code} {e.message}", **extra)
    if data.get("ok") is not True:
        raise FlowError(fail_code, "发送未成功：" + _failure_detail(data), **extra)
    return data


async def _snapshot_keys(client: McpClient, title: str) -> set:
    data = await client.call(
        "wechat_read_messages",
        {"chat": title, "limit": READ_LIMIT},
        timeout=90.0,
    )
    msgs = data.get("messages")
    if data.get("ok") is False or not isinstance(msgs, list):
        raise FlowError("baseline_failed", "读取基线消息失败：" + _failure_detail(data))
    return {message_key(m) for m in msgs if isinstance(m, dict)}


async def _wait_one(client: McpClient, title: str, mention: str, since_ts: int, seen: set, deadline: float, poll_sec: float):
    """等到一条符合条件的未见过回复（取时间最早的一条）；到绝对截止时间返回 None。"""
    while True:
        remaining = deadline - time.time()
        if remaining <= 0:
            return None
        wait_timeout = max(1.0, min(300.0, remaining))
        args = {
            "chat": title,
            "contains": mention,
            "since_ts": since_ts,
            "timeout_sec": wait_timeout,
            "poll_sec": poll_sec,
            "limit": WAIT_LIMIT,
        }
        data = await client.call("wechat_wait_messages", args, timeout=wait_timeout + WAIT_GRACE_SEC)
        if data.get("ok") is False or "messages" not in data:
            raise FlowError("wait_failed", "等待回复失败：" + _failure_detail(data))

        picked = None
        for m in data.get("messages") or []:
            if not isinstance(m, dict):
                continue
            key = message_key(m)
            if key in seen:
                continue
            seen.add(key)
            if m.get("is_self"):
                continue
            text = str(m.get("text") or "")
            if mention not in text:
                continue
            try:
                ts = int(m.get("ts") or 0)
            except (TypeError, ValueError):
                continue
            if ts < since_ts:
                continue
            if picked is None:
                picked = m
        if picked is not None:
            return picked
        # 这一轮没拿到可用新消息（比如服务端立即返回了已见过的旧消息/自己发的消息）：
        # 歇一下再问，避免空转；仍以绝对截止时间兜底。
        await asyncio.sleep(max(0.2, min(poll_sec, 1.0)))


async def run_flow(client: McpClient, *, group_arg: str, book_arg: str, pick: int,
                   mention: str, timeout_sec: float, poll_sec: float,
                   gap_min: float = DEFAULT_GAP_MIN_SEC, gap_max: float = DEFAULT_GAP_MAX_SEC) -> dict:
    mention = mention or DEFAULT_MENTION
    book, request_text = build_request(book_arg)
    if not book:
        raise FlowError("bad_argument", "书名不能为空")
    sent_log: list = []
    waited_ms = 0

    # 1. 解析群名 → 真实标题（先缓一下再开始调工具）
    await _gap(gap_min, gap_max, "list_chats")
    chats_data = await client.call("wechat_list_chats", {"limit": LIST_LIMIT}, timeout=60.0)
    chats = chats_data.get("chats")
    if not isinstance(chats, list):
        raise FlowError("list_failed", "列会话失败：" + _failure_detail(chats_data))
    chat = resolve_chat(chats, group_arg)
    title = _strip(chat.get("title"))
    _log(f"group resolved: {title}")

    # 2. 拍基线（发出前已有的 @云容 不算回复）
    await _gap(gap_min, gap_max, "read baseline")
    seen = await _snapshot_keys(client, title)

    def base(stage: str) -> dict:
        return {
            "group": title,
            "book": book,
            "request": request_text,
            "stage": stage,
            "sent": list(sent_log),
            "waited_ms": waited_ms,
        }

    async def wait_reply(stage: str, since_ts: int, deadline: float):
        nonlocal waited_ms
        w0 = time.time()
        try:
            found = await _wait_one(client, title, mention, since_ts, seen, deadline, poll_sec)
        except FlowError as e:
            waited_ms += int((time.time() - w0) * 1000)
            e.extra.setdefault("group", title)
            e.extra.setdefault("book", book)
            e.extra.setdefault("request", request_text)
            e.extra.setdefault("stage", stage)
            e.extra.setdefault("sent", list(sent_log))
            e.extra.setdefault("waited_ms", waited_ms)
            raise
        waited_ms += int((time.time() - w0) * 1000)
        return found

    # 3. 发请求：「找+书名」
    await _gap(gap_min, gap_max, "send request")
    t0 = time.time()
    await _send_text(
        client, title, request_text, "send_failed",
        extra={"group": title, "book": book, "request": request_text, "sent": list(sent_log)},
    )
    sent_log.append({"at": _now_iso(time.time()), "text": request_text})
    _log("request sent")

    # 4. 第一次等待：等列表或找不到（歇完再开始计时，超时窗不被间隔吃掉）
    await _gap(gap_min, gap_max, "wait list")
    reply = await wait_reply("list", int(t0), time.time() + timeout_sec)
    if reply is None:
        _log("timeout waiting list")
        return {"ok": True, "outcome": "timeout", **base("list"), "timeout_sec": timeout_sec}

    list_reply = _reply_view(reply)
    _log(f"reply[list] from {list_reply['sender'] or '?'}")
    kind = classify_list_reply(list_reply["text"])
    if kind == "not_found":
        _log("not found")
        return {"ok": True, "outcome": "not_found", **base("list"), "reply": list_reply}
    if kind != "found":
        _log("unrecognized reply at list stage")
        return {"ok": True, "outcome": "unrecognized_reply", **base("list"), "reply": list_reply}

    picked_ctx = {"picked": pick, "list_reply": list_reply}

    # 5. 发序号选书（纯数字，如 1；认到「共为您找到」就发，不校验列表）
    await _gap(gap_min, gap_max, "send pick")
    pick_text = str(pick)
    t1 = time.time()
    await _send_text(
        client, title, pick_text, "pick_send_failed",
        extra={"group": title, "book": book, "request": request_text, **picked_ctx,
               "sent": list(sent_log), "waited_ms": waited_ms},
    )
    sent_log.append({"at": _now_iso(time.time()), "text": pick_text})
    _log(f"pick sent: {pick_text}")

    # 6. 第二次等待：等下载链接（歇完再开始计时）
    await _gap(gap_min, gap_max, "wait link")
    reply2 = await wait_reply("link", int(t1), time.time() + timeout_sec)
    if reply2 is None:
        _log("timeout waiting link")
        return {"ok": True, "outcome": "timeout", **base("link"), **picked_ctx, "timeout_sec": timeout_sec}

    link_reply = _reply_view(reply2)
    _log(f"reply[link] from {link_reply['sender'] or '?'}")
    kind2, data2 = classify_link_reply(link_reply["text"])

    if kind2 == "not_found":
        _log("not found after pick")
        return {"ok": True, "outcome": "not_found", **base("link"), **picked_ctx, "reply": link_reply}
    if kind2 != "download_link":
        _log("unrecognized reply at link stage")
        return {"ok": True, "outcome": "unrecognized_reply", **base("link"), **picked_ctx,
                "reply": link_reply}

    _log("download link received")
    return {
        "ok": True, "outcome": "download_link", **base("link"), **picked_ctx,
        "url": data2["url"],
        "reply": link_reply,
    }


def _load_mcp():
    try:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
    except Exception as exc:
        raise FlowError(
            "mcp_unavailable",
            f"当前解释器无法导入 mcp（{type(exc).__name__}: {exc}）；"
            "请用装好 mcp 的 Python 运行（如 %LOCALAPPDATA%\\dsh-wechat314\\venv\\Scripts\\python.exe）",
        )
    return ClientSession, StdioServerParameters, stdio_client


def _repo_dir(override: str) -> Path:
    raw = override or os.environ.get("WECHAT_MCP_REPO") or str(DEFAULT_REPO)
    return Path(raw).expanduser().resolve()


@asynccontextmanager
async def open_client(server_dir: str = ""):
    """启动 MCP stdio 服务并 initialize；整个 with 块共用一个会话与一个服务进程。"""
    ClientSession, StdioServerParameters, stdio_client = _load_mcp()
    repo = _repo_dir(server_dir)
    entry = repo / "run_server.py"
    if not entry.is_file():
        raise FlowError(
            "server_not_found",
            f"找不到 MCP 服务入口 {entry}；可用 --server-dir 或环境变量 WECHAT_MCP_REPO 指定仓库目录",
        )
    env = dict(os.environ)
    env["WECHAT_MCP_PYTHON"] = sys.executable
    env["PYTHONIOENCODING"] = "utf-8"
    env.setdefault("PYTHONUTF8", "1")
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(entry)],
        cwd=str(repo),
        env=env,
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            yield McpClient(session)


async def _amain(args) -> dict:
    try:
        async with open_client(args.server_dir) as client:
            return await run_flow(
                client,
                group_arg=args.group,
                book_arg=args.book,
                pick=args.pick,
                mention=args.mention,
                timeout_sec=args.timeout,
                poll_sec=args.poll,
                gap_min=args.gap_min,
                gap_max=args.gap_max,
            )
    except FlowError as e:
        out = {"ok": False, "error": {"code": e.code, "message": e.message}}
        for k, v in e.extra.items():
            out.setdefault(k, v)
        return out
    except Exception as e:
        return {"ok": False, "error": {"code": "internal_error", "message": f"{type(e).__name__}: {e}"}}


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="微信客服 @云容 找书流程：发「找+书名」到群，认「共为您找到」就发序号，再等带链接的回复并返回 url。",
    )
    p.add_argument("--group", required=True, help="目标群名（可给群名中的一段；脚本会解析成库里的真实会话标题）")
    p.add_argument("--book", required=True, help="书名（首尾带《》会自动去掉）；脚本发送「找+书名」到群里")
    p.add_argument("--pick", type=int, default=DEFAULT_PICK, help="要发送的序号数字，默认 1（不解析回复列表）")
    p.add_argument("--mention", default=DEFAULT_MENTION, help="算作回复的正文关键字，默认 @云容")
    p.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SEC, help="每次等回复的秒数，默认 180（超过即超时）")
    p.add_argument("--poll", type=float, default=DEFAULT_POLL_SEC, help="内部轮询间隔秒数，默认 1.0（0.3–10）")
    p.add_argument("--gap-min", type=float, default=DEFAULT_GAP_MIN_SEC, help="动作之间随机等待的下限秒数，默认 1.5")
    p.add_argument("--gap-max", type=float, default=DEFAULT_GAP_MAX_SEC, help="动作之间随机等待的上限秒数，默认 4.0；min=max=0 关闭间隔")
    p.add_argument("--server-dir", default="", help="dsh-wechat-mcp 仓库目录（默认 ~/.dsh/wechat-mcp/dsh-wechat-mcp）")
    return p


def _validate(args) -> list:
    problems = []
    if not _strip(args.group):
        problems.append("--group 不能为空")
    _, request_text = build_request(args.book)
    if request_text == "找":
        problems.append("--book 不能为空")
    if args.pick < 1:
        problems.append("--pick 至少为 1")
    if not (1.0 <= args.timeout <= 3600.0):
        problems.append("--timeout 需在 1–3600 秒之间")
    if not (0.3 <= args.poll <= 10.0):
        problems.append("--poll 需在 0.3–10 秒之间")
    if not (0.0 <= args.gap_min <= 60.0):
        problems.append("--gap-min 需在 0–60 秒之间")
    if not (0.0 <= args.gap_max <= 60.0):
        problems.append("--gap-max 需在 0–60 秒之间")
    if args.gap_min > args.gap_max:
        problems.append("--gap-min 不能大于 --gap-max")
    return problems


def _emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    args = _build_parser().parse_args(argv)
    problems = _validate(args)
    if problems:
        _emit({"ok": False, "error": {"code": "bad_argument", "message": "；".join(problems)}})
        return 2
    try:
        result = asyncio.run(_amain(args))
    except KeyboardInterrupt:
        result = {"ok": False, "error": {"code": "interrupted", "message": "被用户中断"}}
    _emit(result)
    return 0 if result.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())
