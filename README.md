# personal-agent

用 LangChain / LangGraph + Claude 做的私人 AI 助理，透過 LINE 聊天：

- 聊天，有對話記憶
- 查 Google Calendar 行程
- Skills：用 `skills/` 教它關於你的資訊與做事方式
- RAG：把筆記、文件、PDF 放進 `knowledge/`，它會用語意搜尋找答案並標註來源
- Prompt：system prompt 在 `prompts/system.md`，直接改，LINE 傳 `/reload` 即生效

## 設定

1. `cp .env.example .env`，填入 `ANTHROPIC_API_KEY`
2. LINE：
   - 到 LINE Developers Console 建立 Messaging API channel
   - Basic settings 取得 Channel secret → `LINE_CHANNEL_SECRET`
   - Messaging API 頁面發行 Channel access token (long-lived) → `LINE_CHANNEL_ACCESS_TOKEN`
   - 在 LINE Official Account Manager 關閉「自動回應訊息」，開啟 Webhook
3. Google Calendar：
   - Google Cloud Console 建專案 → 啟用 Google Calendar API
   - 設定 OAuth 同意畫面（External，把自己加進 Test users）
   - 建立 OAuth client ID（Desktop app）→ 下載存成專案根目錄的 `credentials.json`
   - `uv run personal-agent-google-auth`
4. 知識庫：把檔案（`.md` / `.txt` / `.pdf`）放進 `knowledge/`，執行 `uv run personal-agent-ingest`。檔案有變動就重跑一次

## 執行

```bash
uv run personal-agent-bot
cloudflared tunnel --url http://localhost:8000
```

把 cloudflared 印出的 `https://xxxx.trycloudflare.com` 加上 `/callback`，貼到 LINE Developers Console 的 Webhook URL，按 Verify。quick tunnel 每次重啟網址都會變，長期使用建議部署到雲端或用固定的 Cloudflare Tunnel。

第一次傳訊息給 bot，它會回你的 LINE user id，填進 `.env` 的 `LINE_ALLOWED_USER_IDS` 後重啟。

本機不透過 LINE 測試：`uv run personal-agent-chat`

LINE 指令：`/reset` 清除記憶、`/reload` 重新載入 prompt 與 skills。

## Skills 與知識庫怎麼選

| | Skills (`skills/`) | 知識庫 (`knowledge/`) |
|---|---|---|
| 適合 | 短而重要的資訊、做事步驟、回答規則 | 大量文件、筆記、PDF |
| 載入方式 | 整份載入 | 只取最相關的幾段 |
| 更新 | `/reload` | `uv run personal-agent-ingest` |

新增 skill：建立 `skills/<名稱>/SKILL.md`

```markdown
---
name: my-domain
description: 什麼情況下要用這個 skill（agent 靠這行判斷要不要載入）
---

給 agent 的知識與指示。
```

## 部署到 Cloud Run

GCP 專案 `cloud-run-apps`（`gen-lang-client-0602787227`），與 ig-food-bot 同一個專案、不同服務。

| 項目 | 值 |
|---|---|
| 服務 | `personal-agent`（asia-east1） |
| 網址 | https://personal-agent-472970474772.asia-east1.run.app |
| LINE Webhook URL | `<網址>/callback` |
| 對話記憶 | `gs://gen-lang-client-0602787227-personal-agent-state` |
| Secrets | `personal-agent-line-channel-secret`、`personal-agent-line-access-token`、`personal-agent-gemini-api-key` |
| Gemini key 來源 | `personal-gemini-free` 專案（不綁帳單，與 ig-food-bot 共用免費額度） |

知識庫索引與 embedding 模型在建置時打包進 image，修改 `knowledge/`、`skills/`、`prompts/` 後重新部署：

```bash
gcloud run deploy personal-agent --project gen-lang-client-0602787227 --source . --region asia-east1
```

`--max-instances 1` 是必要的：對話記憶是單一 SQLite 檔，每次回覆後上傳到 Cloud Storage。

看 log：

```bash
gcloud logging read 'resource.labels.service_name="personal-agent"' --project gen-lang-client-0602787227 --limit 30
```

## 功能與確認規則

會修改資料的動作一律由程式強制暫停，使用者回「好」才執行：新增／修改／刪除行程、寄信、外部 app 中非唯讀的工具。查詢類、存草稿、記帳、備忘不需要確認。

## 早安推播

Cloud Scheduler `personal-agent-daily-briefing` 每天 08:00（Asia/Taipei）呼叫 `POST /tasks/daily-briefing`，以 `X-Task-Token` header（Secret `personal-agent-task-token`）驗證。手動觸發：

```bash
gcloud scheduler jobs run personal-agent-daily-briefing --project gen-lang-client-0602787227 --location asia-east1
```

## 串接其他 app（MCP）

在 `mcp_servers.json` 新增一個 server。機密用 `${ENV_NAME}` 引用環境變數，並列在 `requires_env`；環境變數沒設定時該 server 會被略過。工具名稱會加上 server 名稱前綴（例如 `github_list_issues`），`readOnlyHint` 不是 true 的工具自動需要確認，或用 `"always_confirm": true` 讓整個 server 都需要確認。

## 架構

```
src/personal_agent/
├─ connectors/     對外連線模組：每個 app 一個（目前 google.py），共用 base.py 介面
├─ accounts.py     帳號連結：產生一次性授權連結、完成授權、加密存取 token
├─ crypto.py       token 加密（Fernet，金鑰在 Secret Manager）
├─ storage/        資料存取介面：firestore.py（正式）、memory.py（測試）
├─ access.py       權限控管：主人專屬的工具與 skill 不會出現在朋友的對話中
├─ context.py      UserContext：每次對話都帶著「現在是誰」
└─ *_tools / notes / expenses / gmail / google_calendar   工具（都依使用者存取資料）
```

新增一個對外 app：在 `connectors/` 新增一個實作 `Connector` 介面的類別，並在 `connectors/registry.py` 註冊；工具用 `services.accounts.load_token(user_id, "<id>")` 取得該使用者的 token。

## 多人使用與帳號連結

・誰能用：`LINE_ALLOWED_USER_IDS` 白名單；`OWNER_USER_ID` 是主人，可使用 about-me、知識庫、GitHub 等主人專屬功能。
・朋友第一次用行事曆或 Gmail 時，Buddy 會傳一次性授權連結（10 分鐘有效、只能用一次），授權完成後自動推播通知。
・Google app 在 Testing 狀態時，朋友的 Gmail 必須先加進 OAuth 同意畫面的「測試使用者」。
・資料存在 Firestore：`users/{LINE user id}/notes|expenses|connections`，對話記憶在 `checkpoints`。

## 本機開發

不想連 Firestore 時設定 `STORAGE_BACKEND=memory`（資料只存在記憶體）。要連 Firestore 先執行 `gcloud auth application-default login`。

## LINE 選單與按鈕

・底部選單（Rich Menu）有兩頁：主選單（今天、這週、選日期、新增、更多）與「更多」頁，定義在 `src/personal_agent/rich_menu.py` 的 `MAIN_PAGE`、`MORE_PAGE`。點「更多」／「返回」用選單切換，不會送出訊息。修改後先預覽，再上傳（會自動取代舊選單）：

```bash
uv run --group tools personal-agent-rich-menu --preview /tmp/menu
uv run --group tools personal-agent-rich-menu
```

・行程卡片：查行程時回覆 Flex 卡片（`schedule_card.py`）。選單的「今天」「這週」與選日期不經過 AI，直接查 Google 日曆。
・月曆：「選日期」回覆月曆卡片（`calendar_picker.py`），有星期、今天標示與有行程日期的圓點，可切換月份。
・快速回覆按鈕：Buddy 等待確認時，訊息下方會自動出現「✅ 好」「❌ 取消」。
