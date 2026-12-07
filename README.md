# personal-agent

用 LangGraph + Gemini（可切換 Claude）做的私人 AI 助理，透過 LINE 聊天：

- 聊天，有對話記憶
- 查 Google Calendar 行程
- Skills：用 `skills/` 教它關於你的資訊與做事方式
- RAG：把筆記、文件、PDF 放進 `knowledge/`，它會用語意搜尋找答案並標註來源
- Prompt：system prompt 在 `prompts/system.md`，直接改，LINE 傳 `/reload` 即生效

## 設定

1. 建立 `.env`，至少填入：
   - `GOOGLE_API_KEY`（Gemini，AI Studio 免費方案）；改用 Claude 時設 `LLM_PROVIDER=anthropic` 與 `ANTHROPIC_API_KEY`
   - `TOKEN_ENCRYPTION_KEY`（`uv run python -m personal_agent.accounts.crypto` 產生）
   - `OWNER_USER_ID`、`LINE_ALLOWED_USER_IDS`
   - `GOOGLE_MAPS_API_KEY`（Geocoding API，把「信義威秀」這類地點換成縣市、區和座標；每月前 10,000 次免費）
   - 選填：`DEFAULT_CITY`（使用者沒設定住家時用的地點，預設台北）、`GITHUB_MCP_TOKEN`
2. LINE：
   - 到 LINE Developers Console 建立 Messaging API channel
   - Basic settings 取得 Channel secret → `LINE_CHANNEL_SECRET`
   - Messaging API 頁面發行 Channel access token (long-lived) → `LINE_CHANNEL_ACCESS_TOKEN`
   - 在 LINE Official Account Manager 關閉「自動回應訊息」，開啟 Webhook
3. Google 帳號連結（行事曆、Gmail）：
   - Google Cloud Console 啟用 Google Calendar API、Gmail API
   - 設定 OAuth 同意畫面（External，把使用者加進 Test users）
   - 建立 OAuth client ID（Web application），授權重新導向 URI 填 `{PUBLIC_BASE_URL}/oauth/google/callback`
   - 把 client ID、secret 填進 `GOOGLE_OAUTH_CLIENT_ID`、`GOOGLE_OAUTH_CLIENT_SECRET`，`PUBLIC_BASE_URL` 填服務網址
   - 之後在 LINE 跟 Buddy 說「連結 Google」，點連結授權即可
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

## 測試

```bash
uv run --group dev pytest
```

・測試在 `tests/`，全部用記憶體儲存和假的 AI 模型，不會連到 Gemini、LINE、Google 或 Firestore，也不會讀 `.env` 裡的真實設定（`tests/environment.py` 會先填好測試用的值）。
・`test_chat_graph.py`：主對話 graph（選單快捷、確認流程、權限、摘要、早安推播、中斷後退回 checkpoint）
・`test_places_weather.py`：住家／公司設定、早安推播查哪些地點的天氣、氣象署資料解析
・`test_onboarding.py`：新朋友引導、上班日解析、選單快捷判斷
・`test_line_webhook.py`：LINE webhook、加好友、早安推播 endpoint、連續訊息只回一次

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
├─ graph/                 LangGraph：Buddy 的流程圖
│  ├─ chat.py             主對話 graph 的「地圖」：只有 add_node / add_edge
│  ├─ chat_nodes.py       主對話每個節點的實作（路由、加入訊息、摘要、agent、確認、工具）
│  ├─ briefing.py         早安推播 graph：行程、待辦、天氣三路同時查，再由 AI 組成摘要
│  ├─ state.py            ChatState / BriefingState（graph 共用的資料）、TurnContext（這一輪的輸入）
│  ├─ assistant.py        對外入口：build_assistant、ask、daily_briefing、reset_conversation
│  ├─ confirmation.py     哪些動作要確認、確認訊息怎麼寫、「好」怎麼判斷
│  ├─ shortcuts.py        選單快捷：今天／這週／某天的行程不經過 AI
│  ├─ models.py           Gemini 主模型與備援／Anthropic 切換
│  ├─ prompts.py          系統提示、摘要、早安推播提示
│  └─ vision.py           圖片轉文字描述
├─ tools/                 agent 可呼叫的工具（都依使用者存取資料）
│  ├─ google_calendar.py  行程查詢、新增、修改、刪除、找空檔
│  ├─ places.py           住家、公司、上班日；地點換成縣市＋區＋座標
│  ├─ weather.py          氣象署鄉鎮預報（台灣）／Open-Meteo（國外），逐 3 小時
│  ├─ gmail.py · notes.py · expenses.py
│  ├─ knowledge.py        RAG 知識庫
│  ├─ skills.py           load_skill
│  ├─ mcp.py              外部 app（MCP）
│  └─ accounts.py         連結帳號、早安推播設定
├─ line/                  LINE 介面
│  ├─ app.py              FastAPI：webhook、帳號連結、早安推播排程
│  ├─ messages.py         固定回覆文字、訊息切段
│  ├─ rich_menu.py        底部選單
│  ├─ schedule_card.py    行程卡片
│  └─ calendar_picker.py  月曆選日期
├─ accounts/              帳號連結與對外授權
│  ├─ service.py          一次性授權連結、完成授權、加密存取 token
│  ├─ connectors/         每個外部 app 一個（目前 google.py），共用 base.py 介面
│  ├─ google_auth.py      取得已授權的 Google API client
│  └─ crypto.py           token 加密（Fernet，金鑰在 Secret Manager）
├─ storage/               資料存取介面：firestore.py（正式）、memory.py（測試）
├─ config.py · context.py · services.py
└─ cli.py                終端機聊天（本機測試用）
```

### 主對話 graph

```
START ─┬─ 選單快捷 ─→ fetch_schedule ─┬─ 有連結 Google ─→ END（直接回行程卡片）
       │                              └─ 沒連結 ─┐
       └─ 一般訊息 ───────────────────────────────┴→ add_user_message ─┬→ summarize ─┐
                                                                       └─────────────┴→ agent
agent ─┬─ 不用工具 ─→ END
       ├─ 查詢工具 ─→ tools → collect_schedule → agent
       └─ 寫入動作 ─→ confirm（interrupt，等使用者回 ✅／❌）─┬─ ✅ → tools
                                                             └─ ❌ → agent
```

### 早安推播 graph

```
START ─┬→ fetch_calendar ─┐
       ├→ load_places   ─┴→ fetch_weather ─┐   （住家、公司、行程地點各自的天氣）
       └→ fetch_todos ─────────────────────┴→ compose → END
```

印出實際的 graph：`assistant.chat.get_graph().draw_mermaid()`。

### 用 LangGraph Studio 看 graph 執行

```bash
uv run --group dev langgraph dev
```

開啟印出的 Studio UI 網址（需要登入免費的 LangSmith 帳號），選 `chat` 或 `briefing`：

・Studio 用 `graph/studio.py` 建 graph：記憶體儲存、不載入 MCP，不會動到 Firestore 正式資料
・Chat 模式：先建一個帶 context 的 assistant（只要建一次），在 Studio 左上角選它，就能直接打字對話：

```bash
curl -X POST http://127.0.0.1:2024/assistants -H 'Content-Type: application/json' \
  -d '{"graph_id":"chat","name":"Buddy（Studio 主人）","context":{"user_id":"studio-owner","is_owner":true},"if_exists":"do_nothing"}'
```

・Graph 模式：input 填 `{"messages": [{"type": "human", "content": "明天下午三點開會"}]}`，context 填 `{"user_id": "studio-owner", "is_owner": true}`
・停在 `confirm` 時，用 resume 回覆：`{"approved": true, "reply": "好"}` 或 `{"approved": false, "reply": "不用了"}`
・服務也提供 `/`、`/privacy`、`/terms` 三個公開頁面，給 Google OAuth 同意畫面使用（發布成 In production 必須有首頁和隱私權政策）
・`langgraph-api` 停在 0.17：新版需要 mcp 2.x，和 `langchain-mcp-adapters` 衝突；只裝在 dev 群組，不會部署

新增一個對外 app：在 `accounts/connectors/` 新增一個實作 `Connector` 介面的類別，並在 `accounts/connectors/registry.py` 註冊；工具用 `services.accounts.load_token(user_id, "<id>")` 取得該使用者的 token。

## 新朋友引導

・加 Buddy 好友（LINE follow 事件）時，Buddy 會主動打招呼，一題一題問：① 連結 Google（直接附授權連結）② 住哪一區（說明是為了查天氣）③ 在哪一區上班 ④ 哪幾天去公司、哪幾天在家 ⑤ 要不要早安推播。每題都有快速回覆按鈕，也可以按「跳過」或「先不要設定」。
・已經設定過的項目會自動跳過；Google 連結完成後，Buddy 會自動推播下一題。
・沒有觸發加好友事件的新使用者，傳第一句話時也會開始引導；已經在用的人不會被打斷。
・說「重新設定」可以從頭再設定一次（這時每一題都會重問）。
・流程寫在 `graph/onboarding.py`，是 chat graph 的 `onboarding` 節點；進度存在每個人的 preferences（`onboarding_step`）。

## 天氣與地點

・每個人在 LINE 跟 Buddy 說「我住中和，在信義區上班，週三在家工作」，就會各自記下住家、公司、上班日（存在 Firestore 的 `users/{LINE user id}` preferences）。
・地點用 Google Geocoding 換成「縣市＋區＋座標」；台灣地點用中央氣象署鄉鎮預報（368 個鄉鎮市區、逐 3 小時），國外或超過 3 天改用 Open-Meteo。
・氣象署資料從官方的公開鏡像下載（`cwaopendata` S3），不需要授權碼，每個縣市的資料快取 30 分鐘。
・早安推播會查：住家出門前（7–9 點）、公司上班時間（上班日且不是在家工作日）、當天每個有地點的行程時段、住家晚上（18–22 點）。線上會議和整天的行程會略過。

## 多人使用與帳號連結

・誰能用：`LINE_ALLOWED_USER_IDS` 白名單；`OWNER_USER_ID` 是主人，可使用 about-me、知識庫、GitHub 等主人專屬功能。
・朋友第一次用行事曆或 Gmail 時，Buddy 會傳一次性授權連結（10 分鐘有效、只能用一次），授權完成後自動推播通知。
・Google app 在 Testing 狀態時，朋友的 Gmail 必須先加進 OAuth 同意畫面的「測試使用者」。
・資料存在 Firestore：`users/{LINE user id}/notes|expenses|connections`，對話記憶在 `checkpoints`。

## 本機開發

不想連 Firestore 時設定 `STORAGE_BACKEND=memory`（資料只存在記憶體）。要連 Firestore 先執行 `gcloud auth application-default login`。

## LINE 選單與按鈕

・底部選單（Rich Menu）只有一排三顆：今天、這週、選日期，定義在 `src/personal_agent/line/rich_menu.py` 的 `BUTTONS`。三顆都不經過 AI，直接回行程卡片或月曆；其他功能直接打字。修改後先預覽，再上傳（會自動取代並刪除舊選單）：

```bash
uv run --group tools personal-agent-rich-menu --preview /tmp/menu
uv run --group tools personal-agent-rich-menu
```

・行程卡片：查行程時回覆 Flex 卡片（`schedule_card.py`）。選單的「今天」「這週」與選日期不經過 AI，直接查 Google 日曆。
・月曆：「選日期」回覆月曆卡片（`calendar_picker.py`），有星期、今天標示與有行程日期的圓點，可切換月份。
・快速回覆按鈕：Buddy 等待確認時，訊息下方會自動出現「✅ 好」「❌ 取消」。
