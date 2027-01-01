# flow：微信找书业务流程脚本

独立于 MCP 插件本体的两个业务脚本，经 MCP stdio 调用本仓库的工具：追加的只读接口 `wechat_list_chats` / `wechat_read_messages` / `wechat_wait_messages`（见 `PLUS.md`）以及发送接口 `wechat_send_text`。

- `wechat_flow.py`：找**一本**书——发「找<书名>」、等客服回复、按需发序号、拿到下载链接后返回信息（**不下载**）。
- `book_batch.py`：按书单**批量**找书并即时下载——逐本执行，拿到链接立刻下载保存 txt，两本之间随机等待。

## 环境

- Windows + 微信 4.x 桌面端已登录；本仓库的依赖已装（见根 `README.md`、`scripts/setup.ps1`）。
- 一个同时有本仓库依赖和 `mcp` 包的 Python 环境。下面示例使用 `%LOCALAPPDATA%\dsh-wechat314\venv\Scripts\python.exe`，按你的实际环境替换。
- 发送白名单：`%USERPROFILE%\.dsh\wechat-automation\config.json` 的 `allowlist` 必须包含目标会话的真实标题，`allow_any` 保持 `false`。
- 默认从 `~\.dsh\wechat-mcp\dsh-wechat-mcp` 启动 MCP 服务；仓库在别处时用 `--server-dir "<仓库目录>"`（或环境变量 `WECHAT_MCP_REPO`）。
- 在仓库根目录下运行（路径按实际仓库位置替换）：

```powershell
$py = "$env:LOCALAPPDATA\dsh-wechat314\venv\Scripts\python.exe"
$env:PYTHONIOENCODING = "utf-8"
```

## 一、单本：`wechat_flow.py`

```powershell
& $py -X utf8 flow\wechat_flow.py --group "<群名或其中一段>" --book "<书名>"
```

流程：解析真实群名 → 读最近消息拍基线（发出前已有的不算）→ 发 `找<书名>` → 等 3 分钟内别人发的、带 `@云容` 的新回复 → 按关键词判定：含「暂无匹配资源」或「未找到」则 `not_found` 结束；含「共为您找到」则向同一群发序号（默认 `1`）再等带 `@云容` 的下载回复；含 `链接：https://…` 则返回 `download_link`；其它内容判 `unrecognized_reply` 停下，不发任何东西。

| 参数 | 默认 | 说明 |
|---|---|---|
| `--group` | 必填 | 目标群名，可只给一段；完全相等优先，多匹配报 `group_ambiguous` |
| `--book` | 必填 | 书名，首尾空白和成对 `《》` 会被去掉，发送时拼成 `找<书名>` |
| `--pick` | `1` | 列表回复后要发送的序号数字，不校验列表里有没有这一项 |
| `--mention` | `@云容` | 算作客服回复的正文关键字 |
| `--timeout` | `180` | **每次**等回复的秒数（等列表、等链接各算各的） |
| `--poll` | `1.0` | 轮询间隔秒（0.3–10） |
| `--gap-min` / `--gap-max` | `1.5` / `4.0` | 每个动作前随机等待秒数范围（0–60） |
| `--server-dir` | 见上 | 本仓库目录 |

stdout 一行 JSON：成功含 `ok/outcome/group/book/request/sent/waited_ms` 及对应阶段字段；`outcome` 为 `download_link` / `not_found` / `timeout` / `unrecognized_reply` 之一。出错为 `{"ok": false, "error": {"code", "message"}}`。退出码 0 = 正常得出结论，2 = 参数或流程错误。脚本不访问链接、不下载文件；下载链接有效期约两分钟。

## 二、批量：`book_batch.py`

```powershell
# 按书单：默认下载到书单所在目录
& $py -X utf8 flow\book_batch.py --group "<群名>" --list "<书单.txt>"

# 或多书名：必须显式给下载目录
& $py -X utf8 flow\book_batch.py --group "<群名>" --book "<书名一>" --book "<书名二>" --out-dir "<下载目录>"
```

- 书单每行「`序号、找<书名>`」，开头的「找」可有可无；解析成裸书名后去重保序，格式不认的行报错不跳过。
- 每本流程：找书 → 若为列表回复则发 `--pick`（默认 `1`）→ 等下载回复 → **立刻用 urllib 下载**：要求 HTTP 200、非空、≤20 MiB、60 秒超时；先写 `.part`，成功后改名；目标文件已存在且非空则跳过（不搜不等）。
- 两本之间随机等 60–120 秒（`--wait-min` / `--wait-max`，0–3600，min=max=0 关闭）；第一本前不等。
- 单本失败（`not_found` / `timeout` / `unrecognized_reply` / `download_failed` 等）记录后继续下一本；发送类的系统性错误则中止整批，剩余本记 `not_attempted`。
- 共用单本的大部分参数（`--pick`、`--mention`、`--timeout`、`--poll`、`--gap-min` / `--gap-max`、`--server-dir`）；另有 `--list` / `--book` / `--out-dir` / `--wait-min` / `--wait-max`。

stdout 一行 JSON 汇总：

```json
{"ok": true, "outcome": "completed", "group": "…", "out_dir": "…", "total": 3, "downloaded": 2, "skipped_exists": 0, "searched": 3, "failed": 1, "not_attempted": 0,
 "results": [{"index": 1, "book": "…", "status": "downloaded", "saved_path": "…\\xxx.txt", "bytes": 18058, "url": "https://…"}]}
```

`results[i].status` 可能为 `downloaded` / `not_found` / `timeout` / `unrecognized_reply` / `download_failed` / `skipped_exists` / `error` 等，失败项带 `stage`、`reply` 或 `error`。stderr 是按本输出的进度日志。退出码：0 = 汇总 `ok=true`；1 = 整批跑完但有书失败；2 = 参数错误、单本模式错误或发送类系统性错误导致中止。

## 离线测试

在 `flow` 目录下运行（不联网、不碰微信）：

```powershell
& $py -m unittest discover -s . -p "test_*.py" -q
```

共 40 条：`test_wechat_flow.py` 10 条（关键词判定、等待等）；`test_book_batch.py` 30 条（书单解析、文件名清洗、HTTP 下载成功/404/空/超限/非 http、多书名去重、文件名冲突、批量顺序、已存在跳过、单本失败继续、系统性错误中止等）。

## 注意事项

- 只用于合法用途，遵守微信平台规则。自动化发送存在账号被风控的风险，随机等待只是避免固定机械节奏，**不能保证不被封**。
- 回复判定只看「别人发的、正文含 `@云容`、发出后新出现的」最早一条；若等待期间有群友恰好 @ 机器人闲聊，会被当作回复。关键词只认「共为您找到」「暂无匹配资源」「未找到」及 `链接：https://…`，机器人改话术会停下报 `unrecognized_reply`，不会误发序号或下载。
- 只处理第一页列表、只认单条回复；不校验下载内容是否真是 txt/小说，只按非空字节保存；已存在文件不比对、不续传。
- 下载链接约两分钟失效：拿到链接后要立即下载，超时则记 `download_failed`，不自动重找。
- `flow/` 中的脚本与插件本体解耦，改它们不需要重装 MCP 服务。
