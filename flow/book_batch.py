# -*- coding: utf-8 -*-
"""批量找书 + 即时下载 txt（业务流程脚本，独立于 MCP 插件）。

按书单（每行「序号、找<书名>」）或重复的 --book 逐本执行：
  找一本 → 收到链接立刻下载落盘 → 随机等 60–120 秒 → 找下一本。
单本内部沿用 wechat_flow.run_flow（关键词判定、3 分钟等待、1.5–4 秒小间隔），
这里是外层编排；MCP stdio 会话整批只开一个。

用法（解释器要用装有 mcp 的那个，见 README.md）：
  python book_batch.py --group "何以解忧唯有富" --list "<书单.txt>"
  python book_batch.py --group "何以解忧唯有富" --book "书名1" --book "书名2" --out-dir "<目录>"

stdout 只输出一行 JSON 汇总；进度日志在 stderr。
退出码：0 全部 downloaded / skipped_exists；1 批次跑完但有单本失败；2 参数/书单错或中途中止。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

from wechat_flow import (
    DEFAULT_GAP_MAX_SEC,
    DEFAULT_GAP_MIN_SEC,
    DEFAULT_MENTION,
    DEFAULT_PICK,
    DEFAULT_POLL_SEC,
    DEFAULT_TIMEOUT_SEC,
    FlowError,
    build_request,
    open_client,
    run_flow,
)

DEFAULT_WAIT_MIN_SEC = 60.0
DEFAULT_WAIT_MAX_SEC = 120.0
DOWNLOAD_TIMEOUT_SEC = 60.0
MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024
CHUNK_BYTES = 64 * 1024
MAX_STEM_CHARS = 80

LIST_LINE_RE = re.compile(r"^\s*(\d+)\s*[、.．:：)）]\s*(.+?)\s*$")
ILLEGAL_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
RESERVED_NAME_RE = re.compile(r"(?i)^(con|prn|aux|nul|com[1-9]|lpt[1-9])$")
BROWSER_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) dsh-wechat-flow/1.0"

DONE_STATUSES = ("downloaded", "skipped_exists")


class DownloadError(Exception):
    pass


def _log(msg: str) -> None:
    try:
        sys.stderr.write(f"[book_batch] {msg}\n")
        sys.stderr.flush()
    except Exception:
        pass


# ======================================================================
# 书单解析 / 文件名
# ======================================================================
def parse_book_list(text: str) -> list:
    """每行「序号、找<书名>」→ 裸书名列表（去掉开头的「找」前缀，去重保序）。

    不合格式的行直接报错，不猜、不跳过；空行忽略。
    """
    titles: list = []
    seen: set = set()
    for lineno, raw in enumerate(str(text or "").splitlines(), 1):
        line = raw.lstrip("\ufeff").strip()
        if not line:
            continue
        m = LIST_LINE_RE.match(line)
        if not m:
            raise FlowError(
                "list_parse_error",
                f"书单第 {lineno} 行格式不认识（应为「序号、找<书名>」）：{line[:60]}",
                line=lineno,
            )
        content = m.group(2).strip()
        if content.startswith("找"):
            content = content[1:].strip()
        if not content:
            raise FlowError("list_parse_error", f"书单第 {lineno} 行去掉「找」后书名为空", line=lineno)
        if content not in seen:
            seen.add(content)
            titles.append(content)
    if not titles:
        raise FlowError("list_parse_error", "书单里没有可解析的书名")
    return titles


def read_book_list(path: Path) -> list:
    try:
        raw = Path(path).read_bytes()
    except OSError as exc:
        raise FlowError("list_unreadable", f"读不了书单 {path}：{type(exc).__name__}: {exc}")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise FlowError("list_parse_error", f"书单不是 UTF-8 编码：{exc}")
    return parse_book_list(text)


def safe_filename(title: str) -> str:
    """书名 → Windows 安全文件名（含 .txt 后缀）。"""
    stem = ILLEGAL_FILENAME_RE.sub("_", str(title or ""))
    stem = stem.replace("\r", " ").replace("\n", " ").strip().rstrip(". ").strip()
    if len(stem) > MAX_STEM_CHARS:
        stem = stem[:MAX_STEM_CHARS].rstrip(". ").strip()
    if not stem:
        raise FlowError("bad_filename", "书名清洗后为空，无法作为文件名")
    if RESERVED_NAME_RE.match(stem):
        stem = "_" + stem
    return stem + ".txt"


def _existing_nonempty(path: Path):
    try:
        if path.is_file():
            size = path.stat().st_size
            if size > 0:
                return size
    except OSError:
        pass
    return None


# ======================================================================
# 下载
# ======================================================================
def _cleanup_part(part: Path) -> None:
    try:
        part.unlink(missing_ok=True)
    except OSError:
        pass


def download_to(url: str, target: Path, *, timeout: float = DOWNLOAD_TIMEOUT_SEC,
                max_bytes: int = MAX_DOWNLOAD_BYTES) -> int:
    """GET 链接内容写入 target：先写 .part，成功后 os.replace，失败清理。返回字节数。"""
    if not (isinstance(url, str) and url.lower().startswith(("http://", "https://"))):
        raise DownloadError("下载地址不是 http(s) 链接")
    target = Path(target)
    part = target.with_name(target.name + ".part")
    total = 0
    try:
        req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", None) or resp.getcode()
            if status != 200:
                raise DownloadError(f"HTTP {status}")
            declared = resp.headers.get("Content-Length")
            if declared and declared.strip().isdigit() and int(declared) > max_bytes:
                raise DownloadError(f"响应声明大小 {declared} 超过上限 {max_bytes} 字节")
            with open(part, "wb") as fh:
                while True:
                    chunk = resp.read(CHUNK_BYTES)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise DownloadError(f"响应超过上限 {max_bytes} 字节")
                    fh.write(chunk)
                fh.flush()
                os.fsync(fh.fileno())
        if total == 0:
            raise DownloadError("下载内容为空（0 字节）")
        os.replace(part, target)
        return total
    except DownloadError:
        _cleanup_part(part)
        raise
    except urllib.error.HTTPError as exc:
        _cleanup_part(part)
        raise DownloadError(f"HTTP {exc.code} {exc.reason}")
    except Exception as exc:
        _cleanup_part(part)
        raise DownloadError(f"{type(exc).__name__}: {exc}")


# ======================================================================
# 批量编排
# ======================================================================
async def run_batch(client, *, group: str, titles: list, targets: list, out_dir: Path,
                    pick: int = DEFAULT_PICK, mention: str = DEFAULT_MENTION,
                    timeout_sec: float = DEFAULT_TIMEOUT_SEC, poll_sec: float = DEFAULT_POLL_SEC,
                    gap_min: float = DEFAULT_GAP_MIN_SEC, gap_max: float = DEFAULT_GAP_MAX_SEC,
                    wait_min: float = DEFAULT_WAIT_MIN_SEC, wait_max: float = DEFAULT_WAIT_MAX_SEC,
                    list_file=None, flow_runner=run_flow, downloader=download_to,
                    sleep=asyncio.sleep) -> dict:
    results: list = []
    resolved_group = None
    searched_any = False
    abort_error = None
    total_titles = len(titles)

    for idx, (title, target) in enumerate(zip(titles, targets), 1):
        size = _existing_nonempty(target)
        if size is not None:
            _log(f"book {idx}/{total_titles}: {title} -> already downloaded, skip")
            results.append({
                "index": idx, "book": title, "status": "skipped_exists",
                "saved_path": str(target), "bytes": size,
            })
            continue

        if searched_any and wait_max > 0:
            secs = random.uniform(wait_min, wait_max) if wait_max > wait_min else float(wait_max)
            _log(f"wait {secs:.1f}s before book {idx}")
            await sleep(secs)

        searched_any = True
        _log(f"book {idx}/{total_titles}: {title}")
        try:
            out = await flow_runner(
                client,
                group_arg=group,
                book_arg=title,
                pick=pick,
                mention=mention,
                timeout_sec=timeout_sec,
                poll_sec=poll_sec,
                gap_min=gap_min,
                gap_max=gap_max,
            )
        except FlowError as exc:
            abort_error = {"code": exc.code, "message": exc.message}
            results.append({"index": idx, "book": title, "status": "error", "error": abort_error})
            _log(f"aborted at book {idx}: {exc.code} {exc.message}")
            break
        except Exception as exc:
            abort_error = {"code": "internal_error", "message": f"{type(exc).__name__}: {exc}"}
            results.append({"index": idx, "book": title, "status": "error", "error": abort_error})
            _log(f"aborted at book {idx}: internal_error {exc}")
            break

        if out.get("group"):
            resolved_group = out.get("group")
        outcome = out.get("outcome")

        if outcome == "download_link":
            url = out.get("url")
            _log(f"book {idx}: link received, downloading now")
            try:
                nbytes = downloader(url, target)
            except DownloadError as exc:
                _log(f"book {idx}: download failed: {exc}")
                results.append({
                    "index": idx, "book": title, "status": "download_failed", "stage": "download",
                    "url": url, "target": str(target),
                    "error": {"code": "download_failed", "message": str(exc)},
                })
                continue
            except Exception as exc:
                _log(f"book {idx}: download failed: {type(exc).__name__}: {exc}")
                results.append({
                    "index": idx, "book": title, "status": "download_failed", "stage": "download",
                    "url": url, "target": str(target),
                    "error": {"code": "download_failed", "message": f"{type(exc).__name__}: {exc}"},
                })
                continue
            _log(f"book {idx}: downloaded {nbytes} bytes -> {target}")
            results.append({
                "index": idx, "book": title, "status": "downloaded",
                "saved_path": str(target), "bytes": nbytes, "url": url,
            })
            continue

        rec = {"index": idx, "book": title, "status": outcome or "unknown_outcome"}
        for key in ("stage", "reply", "list_reply", "timeout_sec", "sent", "waited_ms"):
            if key in out:
                rec[key] = out[key]
        _log(f"book {idx}: {rec['status']} (stage={rec.get('stage', '?')})")
        results.append(rec)

    if abort_error is not None:
        for j in range(len(results) + 1, total_titles + 1):
            results.append({"index": j, "book": titles[j - 1], "status": "not_attempted"})

    statuses = [r["status"] for r in results]
    downloaded = statuses.count("downloaded")
    skipped = statuses.count("skipped_exists")
    not_attempted = statuses.count("not_attempted")
    failed = total_titles - downloaded - skipped - not_attempted
    searched = total_titles - skipped - not_attempted
    aborted = abort_error is not None

    summary = {
        "ok": (not aborted) and failed == 0,
        "outcome": "aborted" if aborted else "completed",
        "group": resolved_group or group,
        "out_dir": str(out_dir),
        "total": total_titles,
        "downloaded": downloaded,
        "skipped_exists": skipped,
        "searched": searched,
        "failed": failed,
        "not_attempted": not_attempted,
        "results": results,
    }
    if list_file is not None:
        summary["list_file"] = str(list_file)
    if aborted:
        summary["aborted_at"] = results[-not_attempted - 1]["index"] if not_attempted < total_titles else total_titles
        summary["error"] = abort_error
    return summary


# ======================================================================
# CLI
# ======================================================================
def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="批量找书并即时下载 txt：按书单或多个 --book 逐本找，收到链接立刻下载，两本之间随机等 60–120 秒。",
    )
    p.add_argument("--group", required=True, help="目标群名（可只给一段；脚本解析成库里的真实会话标题）")
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--list", dest="list_file", default=None,
                     help="书单 txt（每行「序号、找<书名>」）；不传 --out-dir 时下载到书单所在目录")
    src.add_argument("--book", action="append", default=None, metavar="书名",
                     help="直接传书名（不带「找」），可重复多次传入多本；这种模式必须给 --out-dir")
    p.add_argument("--out-dir", default="", help="下载存放目录；--list 模式默认=书单所在目录")
    p.add_argument("--pick", type=int, default=DEFAULT_PICK, help="要发送的序号数字，默认 1")
    p.add_argument("--mention", default=DEFAULT_MENTION, help="算作回复的正文关键字，默认 @云容")
    p.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SEC, help="每本书每次等回复的秒数，默认 180")
    p.add_argument("--poll", type=float, default=DEFAULT_POLL_SEC, help="单本内部轮询间隔秒数，默认 1.0（0.3–10）")
    p.add_argument("--gap-min", type=float, default=DEFAULT_GAP_MIN_SEC, help="单本内部动作间隔下限，默认 1.5 秒")
    p.add_argument("--gap-max", type=float, default=DEFAULT_GAP_MAX_SEC, help="单本内部动作间隔上限，默认 4.0 秒")
    p.add_argument("--wait-min", type=float, default=DEFAULT_WAIT_MIN_SEC, help="两本书之间随机等待下限，默认 60 秒")
    p.add_argument("--wait-max", type=float, default=DEFAULT_WAIT_MAX_SEC, help="两本书之间随机等待上限，默认 120 秒；min=max=0 关闭")
    p.add_argument("--server-dir", default="", help="dsh-wechat-mcp 仓库目录（默认 ~/.dsh/wechat-mcp/dsh-wechat-mcp）")
    return p


def _validate(args) -> list:
    problems: list = []
    if not str(args.group or "").strip():
        problems.append("--group 不能为空")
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
    if not (0.0 <= args.wait_min <= 3600.0):
        problems.append("--wait-min 需在 0–3600 秒之间")
    if not (0.0 <= args.wait_max <= 3600.0):
        problems.append("--wait-max 需在 0–3600 秒之间")
    if args.wait_min > args.wait_max:
        problems.append("--wait-min 不能大于 --wait-max")
    if args.list_file is None and not str(args.out_dir or "").strip():
        problems.append("--book 模式必须用 --out-dir 指定下载存放目录")
    return problems


def _prepare(args):
    """参数校验通过后：解析书名列表、算好目标路径、建目录。不发任何微信消息。"""
    if args.list_file is not None:
        list_path = Path(args.list_file).expanduser().resolve()
        if not list_path.is_file():
            raise FlowError("list_unreadable", f"找不到书单文件：{list_path}")
        titles = read_book_list(list_path)
        out_dir = (Path(args.out_dir).expanduser().resolve() if str(args.out_dir).strip() else list_path.parent)
    else:
        list_path = None
        titles = []
        seen: set = set()
        for raw in args.book or []:
            title, _ = build_request(raw)
            if not title:
                raise FlowError("bad_argument", "--book 里有空书名")
            if title not in seen:
                seen.add(title)
                titles.append(title)
        if not titles:
            raise FlowError("bad_argument", "没有可处理的书名")
        out_dir = Path(args.out_dir).expanduser().resolve()

    if out_dir.exists() and not out_dir.is_dir():
        raise FlowError("out_dir_error", f"存放路径已存在但不是目录：{out_dir}")
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise FlowError("out_dir_error", f"建不了存放目录 {out_dir}：{type(exc).__name__}: {exc}")

    targets: list = []
    name_owner: dict = {}
    for title in titles:
        fname = safe_filename(title)
        if fname in name_owner and name_owner[fname] != title:
            raise FlowError(
                "filename_collision",
                f"两本书清洗后的文件名相同（{fname}）：{name_owner[fname]!r} 与 {title!r}；请先改名处理",
            )
        name_owner[fname] = title
        targets.append(out_dir / fname)
    return titles, targets, out_dir, list_path


async def _amain(args) -> dict:
    try:
        titles, targets, out_dir, list_path = _prepare(args)
        async with open_client(args.server_dir) as client:
            return await run_batch(
                client,
                group=args.group,
                titles=titles,
                targets=targets,
                out_dir=out_dir,
                pick=args.pick,
                mention=args.mention,
                timeout_sec=args.timeout,
                poll_sec=args.poll,
                gap_min=args.gap_min,
                gap_max=args.gap_max,
                wait_min=args.wait_min,
                wait_max=args.wait_max,
                list_file=list_path,
            )
    except FlowError as e:
        out = {"ok": False, "error": {"code": e.code, "message": e.message}}
        for k, v in e.extra.items():
            out.setdefault(k, v)
        return out
    except Exception as e:
        return {"ok": False, "error": {"code": "internal_error", "message": f"{type(e).__name__}: {e}"}}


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
    if result.get("error"):
        return 2
    if result.get("ok"):
        return 0
    if result.get("outcome") == "completed":
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
