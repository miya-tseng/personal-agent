import asyncio
import hmac
import html
import logging
from collections import defaultdict
from contextlib import AsyncExitStack, asynccontextmanager

import uvicorn
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from linebot.v3.exceptions import InvalidSignatureError
from linebot.v3.messaging import (
    AsyncApiClient,
    AsyncMessagingApi,
    AsyncMessagingApiBlob,
    Configuration,
    PushMessageRequest,
    ReplyMessageRequest,
    ShowLoadingAnimationRequest,
    TextMessage,
)
from linebot.v3.webhook import WebhookParser
from linebot.v3.webhooks import ImageMessageContent, MessageEvent, TextMessageContent

from personal_agent.account_tools import daily_briefing_enabled
from personal_agent.accounts import AccountLinkError
from personal_agent.agent import ask, build_assistant, has_pending_action, reset_conversation, thread_id_for
from personal_agent.config import load_settings
from personal_agent.context import UserContext
from personal_agent.services import build_services
from personal_agent.storage.factory import build_checkpointer

LINE_TEXT_LIMIT = 4900
LINE_MAX_MESSAGES_PER_REQUEST = 5
LOADING_ANIMATION_SECONDS = 60
RESET_COMMANDS = {"/reset", "重新開始"}
RELOAD_COMMANDS = {"/reload"}
DAILY_BRIEFING_PROMPT = (
    "（這是系統排程的早安推播，不是使用者傳的訊息）請依照 daily-briefing skill 整理今天的摘要："
    "今天的行程、今天到期或已過期的待辦、使用者所在城市今天的天氣。開頭用一句早安問候，整體保持簡短。"
    "使用者沒有連結 Google 時，跳過行程，不要附上授權連結。"
)
RESULT_PAGE = """<!DOCTYPE html>
<html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Buddy</title>
<style>body{{font-family:system-ui,sans-serif;display:flex;min-height:90vh;align-items:center;justify-content:center;margin:0;padding:24px;text-align:center;color:#1f2933}}
main{{max-width:360px}}h1{{font-size:1.4rem;margin-bottom:.5rem}}p{{color:#52606d;line-height:1.6}}</style></head>
<body><main><h1>{title}</h1><p>{message}</p></main></body></html>"""

logger = logging.getLogger(__name__)
settings = load_settings()
parser = WebhookParser(settings.line_channel_secret)
user_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
app_state: dict = {}


@asynccontextmanager
async def lifespan(app: FastAPI):
    services = build_services(settings)
    checkpointer = build_checkpointer(settings)
    async with AsyncExitStack() as stack:
        api_client = await stack.enter_async_context(
            AsyncApiClient(Configuration(access_token=settings.line_channel_access_token))
        )
        app_state.update(
            services=services,
            checkpointer=checkpointer,
            line_api=AsyncMessagingApi(api_client),
            line_blob_api=AsyncMessagingApiBlob(api_client),
            assistant=await build_assistant(services, checkpointer),
        )
        yield


app = FastAPI(lifespan=lifespan)


def _user_context(user_id: str) -> UserContext:
    return UserContext(user_id=user_id, is_owner=settings.is_owner(user_id))


def _to_line_messages(text: str) -> list[TextMessage]:
    chunks = [text[index : index + LINE_TEXT_LIMIT] for index in range(0, len(text), LINE_TEXT_LIMIT)]
    return [TextMessage(text=chunk) for chunk in chunks[:LINE_MAX_MESSAGES_PER_REQUEST]]


async def _push(user_id: str, text: str) -> None:
    await app_state["line_api"].push_message(PushMessageRequest(to=user_id, messages=_to_line_messages(text)))


async def _send(reply_token: str, user_id: str, text: str) -> None:
    try:
        await app_state["line_api"].reply_message(ReplyMessageRequest(replyToken=reply_token, messages=_to_line_messages(text)))
    except Exception:
        logger.warning("Reply token expired or invalid, falling back to push message")
        await _push(user_id, text)


async def _answer(user: UserContext, text: str, image: bytes | None = None) -> str:
    if image is None and text in RESET_COMMANDS:
        await reset_conversation(app_state["assistant"], user.user_id)
        return "對話記憶已清除。"
    if image is None and text in RELOAD_COMMANDS and user.is_owner:
        app_state["assistant"] = await build_assistant(app_state["services"], app_state["checkpointer"])
        return "prompt、skills 與外部連接已重新載入。"
    try:
        return await ask(app_state["assistant"], user, text, image=image)
    except Exception:
        logger.exception("Agent failed")
        return "抱歉，我這邊出錯了，請稍後再試。"


async def _read_event_input(event: MessageEvent) -> tuple[str, bytes | None]:
    if isinstance(event.message, ImageMessageContent):
        content = await app_state["line_blob_api"].get_message_content(event.message.id)
        return "", bytes(content)
    return event.message.text.strip(), None


async def _handle_message_event(event: MessageEvent) -> None:
    user_id = event.source.user_id
    if user_id not in settings.line_allowed_user_ids:
        logger.warning("Rejected message from LINE user %s", user_id)
        await _send(event.reply_token, user_id, f"這是私人助理，目前只開放受邀的朋友使用。\n你的 LINE user id：{user_id}")
        return
    async with user_locks[user_id]:
        try:
            await app_state["line_api"].show_loading_animation(
                ShowLoadingAnimationRequest(chatId=user_id, loadingSeconds=LOADING_ANIMATION_SECONDS)
            )
        except Exception:
            logger.warning("Failed to show loading animation", exc_info=True)
        try:
            text, image = await _read_event_input(event)
        except Exception:
            logger.exception("Failed to download LINE message content")
            await _send(event.reply_token, user_id, "抱歉，我讀不到這張圖片，可以再傳一次嗎？")
            return
        reply = await _answer(_user_context(user_id), text, image)
        await _send(event.reply_token, user_id, reply)


@app.post("/callback")
async def callback(request: Request, x_line_signature: str = Header(...)):
    body = (await request.body()).decode("utf-8")
    try:
        events = parser.parse(body, x_line_signature)
    except InvalidSignatureError:
        raise HTTPException(status_code=400, detail="Invalid signature")
    private_message_events = [
        event
        for event in events
        if isinstance(event, MessageEvent)
        and isinstance(event.message, (TextMessageContent, ImageMessageContent))
        and event.source.type == "user"
    ]
    await asyncio.gather(*(_handle_message_event(event) for event in private_message_events))
    return "OK"


def _result_page(title: str, message: str, status_code: int = 200) -> HTMLResponse:
    return HTMLResponse(RESULT_PAGE.format(title=html.escape(title), message=html.escape(message)), status_code=status_code)


@app.get("/connect/{state_token}")
async def start_account_link(state_token: str):
    try:
        authorization_url = await asyncio.to_thread(app_state["services"].accounts.authorization_redirect, state_token)
    except AccountLinkError as error:
        return _result_page("連結失效", str(error), status_code=410)
    return RedirectResponse(authorization_url, status_code=302)


@app.get("/oauth/{connector_id}/callback")
async def finish_account_link(connector_id: str, state: str = "", code: str = "", error: str = ""):
    if error or not code or not state:
        return _result_page("沒有完成連結", "你取消了授權，或授權過程中斷。可以回 LINE 再要一次連結。", status_code=400)
    try:
        user_id, account_label = await asyncio.to_thread(
            app_state["services"].accounts.complete_link, connector_id, state, code
        )
    except AccountLinkError as link_error:
        return _result_page("連結失效", str(link_error), status_code=410)
    except Exception:
        logger.exception("Account linking failed for connector %s", connector_id)
        return _result_page("連結失敗", "授權時發生錯誤，請回 LINE 再試一次。", status_code=500)
    display_name = app_state["services"].accounts.connectors[connector_id].display_name
    try:
        await _push(user_id, f"✅ 已連結 {display_name}：{account_label}\n現在可以問我行程、請我排行程或查信了。")
    except Exception:
        logger.warning("Failed to push link confirmation", exc_info=True)
    return _result_page("連結成功 🎉", f"已連結 {account_label}。可以關掉這個頁面，回到 LINE 繼續使用。")


async def _push_daily_briefing(user_id: str) -> None:
    async with user_locks[user_id]:
        assistant = app_state["assistant"]
        user = _user_context(user_id)
        thread_id = None
        if await has_pending_action(assistant, user_id):
            thread_id = f"{thread_id_for(user_id)}-briefing"
        briefing = await ask(assistant, user, DAILY_BRIEFING_PROMPT, thread_id=thread_id)
        await _push(user_id, briefing)


@app.post("/tasks/daily-briefing")
async def daily_briefing(x_task_token: str = Header(default="")):
    if not settings.task_token or not hmac.compare_digest(x_task_token, settings.task_token):
        raise HTTPException(status_code=403, detail="Forbidden")
    services = app_state["services"]
    recipients = [
        user_id
        for user_id in settings.line_allowed_user_ids
        if await asyncio.to_thread(daily_briefing_enabled, services, user_id)
    ]
    results = await asyncio.gather(*(_push_daily_briefing(user_id) for user_id in recipients), return_exceptions=True)
    failures = [result for result in results if isinstance(result, Exception)]
    for failure in failures:
        logger.error("Daily briefing failed", exc_info=failure)
    return {"sent": len(results) - len(failures), "failed": len(failures)}


@app.get("/health")
async def health():
    return {"status": "ok"}


def main() -> None:
    logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
    if not settings.line_channel_secret or not settings.line_channel_access_token:
        raise SystemExit("請在 .env 設定 LINE_CHANNEL_SECRET 與 LINE_CHANNEL_ACCESS_TOKEN")
    if not settings.line_allowed_user_ids:
        logger.warning("LINE_ALLOWED_USER_IDS 是空的，所有人都會被拒絕；傳訊息給 bot 即可看到自己的 user id。")
    uvicorn.run(app, host=settings.server_host, port=settings.server_port)


if __name__ == "__main__":
    main()
