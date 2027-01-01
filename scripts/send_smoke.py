# -*- coding: utf-8 -*-
"""一次性冒烟：经 MCP 向「文件传输助手」发一条「你好」，再回读本地库确认。

只发一次，不重试。用法：
  python scripts/send_smoke.py
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TARGET = "文件传输助手"
TEXT = "你好"


def _payload(res) -> dict:
    return json.loads(res.content[0].text)


def _dump(tag: str, obj) -> None:
    print(tag + ": " + json.dumps(obj, ensure_ascii=False))


def _view(m: dict) -> dict:
    return {k: m.get(k) for k in ("ts", "time", "sender", "text", "is_self")}


async def main() -> int:
    os.environ.setdefault("WECHAT_MCP_PYTHON", sys.executable)
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(
        command=sys.executable,
        args=[str(REPO / "run_server.py")],
        cwd=str(REPO),
        env={**os.environ, "WECHAT_MCP_PYTHON": os.environ["WECHAT_MCP_PYTHON"], "PYTHONIOENCODING": "utf-8"},
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            st = _payload(await session.call_tool("wechat_status", {}))
            _dump("status", {k: st.get(k) for k in ("ok", "account", "nickname", "current_chat", "allowlist", "allow_any", "error")})
            if not st.get("ok"):
                return 1

            base = _payload(await session.call_tool("wechat_read_messages", {"chat": TARGET, "limit": 5}))
            if "messages" not in base:
                _dump("baseline_failed", base)
                return 1
            bmsgs = base.get("messages") or []
            _dump("baseline", {"count": base.get("count"), "last": _view(bmsgs[-1]) if bmsgs else None})

            started = int(time.time())
            try:
                sent = _payload(
                    await asyncio.wait_for(
                        session.call_tool("wechat_send_text", {"to": TARGET, "text": TEXT, "verify": True}),
                        timeout=240,
                    )
                )
            except asyncio.TimeoutError:
                _dump("send", {"ok": False, "error": {"code": "client_timeout", "message": "客户端等待 240s 未返回，不确定是否已发出"}})
                return 1
            v = sent.get("verify") if isinstance(sent.get("verify"), dict) else {}
            m = v.get("matched") or {}
            _dump(
                "send",
                {
                    "ok": sent.get("ok"),
                    "error": sent.get("error"),
                    "elapsed_ms": sent.get("elapsed_ms"),
                    "accepted": sent.get("accepted"),
                    "response": sent.get("response"),
                    "verify": {"verified": v.get("verified"), "reason": v.get("reason"), "matched": _view(m) if m else None},
                },
            )
            if not sent.get("ok"):
                return 1

            back = _payload(await session.call_tool("wechat_read_messages", {"chat": TARGET, "limit": 8}))
            hit = [
                x
                for x in (back.get("messages") or [])
                if x.get("is_self") and TEXT in (x.get("text") or "").strip() and int(x.get("ts") or 0) >= started - 2
            ]
            _dump("readback", {"ok": "messages" in back, "found": bool(hit), "matched": [_view(x) for x in hit], "error": back.get("error")})
            return 0 if (sent.get("accepted") and hit) else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(asyncio.run(main()))
