# Plus 追加接口（只追加、不改原版）

本仓库是 [lehuaner/dsh-wechat-mcp](https://github.com/lehuaner/dsh-wechat-mcp) 的副本（MIT，见 `LICENSE`）。
原版 6 个工具的签名、返回结构与内部行为全部保持上游原样；我们自己的通用能力以**追加新工具**的方式提供，实现集中在 `src/wechat_mcp/plus.py`。

## 原版接口（未改动）

`wechat_status`、`wechat_list_sessions`、`wechat_get_messages`、`wechat_send_text`、`wechat_send_file`、`wechat_send_image`

## 追加接口

### `wechat_list_chats(limit=20)`

- 列出最近会话，`limit` 1–100，按最近活跃排序。
- `title` 取库里联系人的备注/昵称（群聊为群名），用于确认目标会话的准确名字；原版 `wechat_list_sessions` 的 `name` 行为不变。
- 返回：

```json
{"count": 2, "chats": [{"title": "群名", "username": "123@chatroom", "summary": "摘要", "unread": 0, "last_time": "2027-01-01 21:00:00", "ts": 1798760000}]}
```

- 已知瑕疵：个别公众号聚合会话（`brandsessionholder`）标题显示异常，待查。

### `wechat_read_messages(chat, limit=20, sender=None, contains=None, since_ts=None)`

- 按会话名直接读本地消息库，**不切换微信窗口**；过滤在服务端完成，只回传命中的消息。
- `chat`：会话名（用 `wechat_list_chats` 确认真实名）。
- `limit`：1–50，默认 20；只看该会话最近 50 条，命中超过 `limit` 取最新 N 条，按时间正序输出。
- `sender`：发送者显示名，完全相等（去首尾空格后比较）。
- `contains`：正文包含的子串，区分大小写（例如 `"@昵称"`）。
- `since_ts`：Unix 时间戳（秒），只保留 `ts >= since_ts` 的消息。
- 返回：

```json
{"chat": "群名", "count": 1, "messages": [{"id": "123", "type": "text", "type_label": "文本", "text": "@昵称 您好", "sender": "客服A", "is_self": false, "time": "2027-01-01 21:00:00", "ts": 1798760000}]}
```

- 群消息正文去掉 `wxid_xxx:` 这层前缀只作用于 Plus 工具；原版 `wechat_get_messages` 的输出口径不变。

### `wechat_wait_messages(chat, sender=None, contains=None, since_ts=None, timeout_sec=60, poll_sec=1.0, limit=20)`

- 等待指定会话里符合条件的消息，拿到第一批匹配就返回。
- `since_ts` 不给：只等调用之后到达的新消息；给了：先回看该时间及之后已有的消息，没有匹配再继续等新消息。
- `timeout_sec` 1–300（默认 60）；`poll_sec` 0.3–10（默认 1）；`limit` 1–50（默认 20），命中多时取最新 N 条。
- 等待期间占用微信操作锁，其他微信工具排队；最长 300 秒。
- 返回：

```json
{"ok": true, "chat": "群名", "found": true, "timed_out": false, "messages": [], "waited_ms": 48, "elapsed_ms": 1200}
```

超时：`found=false`、`timed_out=true`、`messages=[]`；等待中读库一直失败时附加 `last_error`。

### 错误

失败时返回 `{"ok": false, "error": {"code": "...", "message": "...", "hint": "..."}}`；参数非法（空 chat、`since_ts` 非整数）返回 `bad_argument`，不会触碰 worker。

## 运行环境

- MCP 服务端进程需要装 `mcp` 与 `wechatauto` 的 Python 解释器（本机：`%LOCALAPPDATA%\dsh-wechat314\venv\Scripts\python.exe`）。
- bridge 拉起 worker 时优先用环境变量 `WECHAT_MCP_PYTHON` 指定的解释器，否则退回 `%LOCALAPPDATA%\dsh-wechat\venv`；在 MCP 客户端配置里把 `WECHAT_MCP_PYTHON` 指向同一个解释器最稳。

## 测试

```powershell
# 离线单测：原版 + Plus
python -m unittest discover -s tests -v

# 端到端只读冒烟（真实 MCP stdio，不发送、不切窗口）
python scripts/plus_smoke.py
```

`tests/test_plus.py` 覆盖：群前缀剥离、sender/contains/since_ts 过滤、limit 取最新、seen 去重、真实标题与会话解析、等待（回看命中 / 超时 / 只取新到达 / 读库出错带 last_error）、原版与新增工具签名。
