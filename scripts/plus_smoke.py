# -*- coding: utf-8 -*-
"""Plus 追加接口的 MCP 端到端只读冒烟：只读本地库，不发送、不切窗口。

用法：
  python scripts/plus_smoke.py
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from mcp import ClientSession, StdioServerParameters  # noqa: E402
from mcp.client.stdio import stdio_client  # noqa: E402


def _payload(res) -> dict:
    return json.loads(res.content[0].text)


async def main() -> int:
    # MCP 服务端跑在运行本脚本的解释器里（需装 mcp + wechatauto）；worker 也默认用同一解释器
    os.environ.setdefault("WECHAT_MCP_PYTHON", sys.executable)
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(REPO / "run_server.py")],
        cwd=str(REPO),
        env={**os.environ, "WECHAT_MCP_PYTHON": os.environ["WECHAT_MCP_PYTHON"], "PYTHONIOENCODING": "utf-8"},
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            info = getattr(init, "server_info", None) or getattr(init, "serverInfo", None)
            print("server:", getattr(info, "name", "?"), getattr(info, "version", "?"))
            tools = [t.name for t in (await session.list_tools()).tools]
            print("tools:", ", ".join(tools))

            chats = _payload(await session.call_tool("wechat_list_chats", {"limit": 20}))
            if "chats" not in chats:
                print("list_chats failed:", json.dumps(chats, ensure_ascii=False)[:400])
                return 1
            first = (chats.get("chats") or [{}])[0]
            print("list_chats ok | count:", chats.get("count"), "| first title:", first.get("title"))

            group = next(
                (c for c in chats.get("chats", []) if str(c.get("username", "")).endswith("@chatroom")),
                None,
            )
            if not group:
                print("最近 20 个会话里没有群聊，跳过读消息与等待")
                return 0
            title = group["title"]

            res = _payload(await session.call_tool("wechat_read_messages", {"chat": title, "limit": 5}))
            msgs = res.get("messages") or []
            print(
                "read_messages | count:", res.get("count"),
                "| senders:", [m.get("sender") for m in msgs],
                "| ordered:", [m.get("ts") for m in msgs] == sorted(m.get("ts") or 0 for m in msgs),
            )

            if msgs:
                sender = msgs[-1]["sender"]
                res = _payload(
                    await session.call_tool(
                        "wechat_read_messages",
                        {"chat": title, "sender": sender, "limit": 50},
                    )
                )
                got = res.get("messages") or []
                print(
                    "filter sender | count:", res.get("count"),
                    "| all match:", all(m["sender"].strip() == sender.strip() for m in got),
                    "| all have sender:", all(m.get("sender") for m in got),
                )

            res = _payload(
                await session.call_tool(
                    "wechat_wait_messages",
                    {
                        "chat": title,
                        "since_ts": int(time.time()) - 3600,
                        "timeout_sec": 2,
                        "poll_sec": 0.5,
                        "limit": 3,
                    },
                )
            )
            print(
                "wait_messages | ok:", res.get("ok"), "| found:", res.get("found"),
                "| timed_out:", res.get("timed_out"),
                "| count:", len(res.get("messages") or []),
                "| waited_ms:", res.get("waited_ms"),
            )
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(asyncio.run(main()))
