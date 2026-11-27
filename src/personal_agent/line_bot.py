import asyncio
import hmac
import html
import logging
import re
from collections import defaultdict
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import uvicorn
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from linebot.v3.exceptions import InvalidSignatureError
from linebot.v3.messaging import (
    AsyncApiClient,
    AsyncMessagingApi,
    AsyncMessagingApiBlob,
    Configuration,
    MessageAction,
    PushMessageRequest,
    QuickReply,
    QuickReplyItem,
    ReplyMessageRequest,
    ShowLoadingAnimationRequest,
    TextMessage,
)
from linebot.v3.messaging.models.message import Message
from linebot.v3.webhook import WebhookParser
from linebot.v3.webhooks import ImageMessageContent, MessageEvent, PostbackEvent, TextMessageContent

from personal_agent.account_tools import daily_briefing_enabled
from personal_agent.accounts import AccountLinkError
from personal_agent.agent import ask, build_assistant, has_pending_action, reset_conversation, schedule_artifacts, thread_id_for
from personal_agent.calendar_picker import build_month_picker, month_range, parse_day_data, parse_month_data
from personal_agent.config import load_settings
from personal_agent.context import UserContext
from personal_agent.google_auth import GoogleNotAuthorizedError
from personal_agent.google_calendar import schedule_artifact
from personal_agent.rich_menu import HELP_TEXT, PICK_DATE_DATA, TODAY_SCHEDULE_TEXT, WEEK_SCHEDULE_TEXT
from personal_agent.schedule_card import build_schedule_card
from personal_agent.services import build_services
from personal_agent.storage.factory import build_checkpointer

LINE_TEXT_LIMIT = 4900
LINE_MAX_MESSAGES_PER_REQUEST = 5
LOADING_ANIMATION_SECONDS = 60
RESET_COMMANDS = {"/reset", "重新開始"}
RELOAD_COMMANDS = {"/reload"}
CONFIRMATION_QUICK_REPLY = QuickReply(
    items=[
        QuickReplyItem(action=MessageAction(label="✅ 好", text="好")),
        QuickReplyItem(action=MessageAction(label="❌ 取消", text="取消")),
    ]
)
PICKED_DATE_QUESTION = "{date} 有什麼行程？"
PICKED_DATE_PATTERN = re.compile(r"(\d{4}-\d{2}-\d{2}) 有什麼行程？")
HELP_REPLY = """我可以幫你：
・行程：「明天下午三點開會」「下週哪天晚上有空」「把牙醫改到五點」
・記帳：「午餐 150」「這個月花多少」
・備忘：「記一下週五繳電話費」
・信件：「有什麼新信」「幫我回這封」
・天氣：「明天要帶傘嗎」
・圖片：傳海報或發票照片，我幫你排行程或記帳
・翻譯、潤稿、摘要長文

新增或修改行程、寄信前，我都會先問你確認。
點選單的「更多」可以看到其他功能，說「重新開始」可以清除對話記憶。"""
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


def _to_line_messages(text: str, quick_reply: QuickReply | None = None, leading: list[Message] | None = None) -> list[Message]:
    leading = leading or []
    chunks = [text[index : index + LINE_TEXT_LIMIT] for index in range(0, len(text), LINE_TEXT_LIMIT)] if text else []
    chunks = chunks[: LINE_MAX_MESSAGES_PER_REQUEST - len(leading)]
    text_messages = [
        TextMessage(text=chunk, quickReply=quick_reply if index == len(chunks) - 1 else None)
        for index, chunk in enumerate(chunks)
    ]
    return [*leading, *text_messages]


async def _push(user_id: str, text: str, quick_reply: QuickReply | None = None, leading: list[Message] | None = None) -> None:
    messages = _to_line_messages(text, quick_reply, leading)
    await app_state["line_api"].push_message(PushMessageRequest(to=user_id, messages=messages))


async def _send(
    reply_token: str,
    user_id: str,
    text: str,
    quick_reply: QuickReply | None = None,
    leading: list[Message] | None = None,
) -> None:
    messages = _to_line_messages(text, quick_reply, leading)
    try:
        await app_state["line_api"].reply_message(ReplyMessageRequest(replyToken=reply_token, messages=messages))
    except Exception:
        logger.warning("Reply token expired or invalid, falling back to push message")
        await _push(user_id, text, quick_reply, leading)


def _menu_schedule_range(text: str) -> tuple[date, date] | None:
    today = _today()
    if text == TODAY_SCHEDULE_TEXT:
        return today, today
    if text == WEEK_SCHEDULE_TEXT:
        return today, today + timedelta(days=6 - today.weekday())
    match = PICKED_DATE_PATTERN.fullmatch(text)
    if match:
        picked = date.fromisoformat(match.group(1))
        return picked, picked
    return None


async def _reply_with_schedule(reply_token: str, user_id: str, date_range: tuple[date, date]) -> bool:
    try:
        artifact = await asyncio.to_thread(schedule_artifact, app_state["services"], user_id, *date_range)
    except GoogleNotAuthorizedError:
        return False
    card = build_schedule_card([artifact])
    if card is None:
        return False
    await _send(reply_token, user_id, "", leading=[card])
    return True


async def _schedule_cards(user_id: str, thread_id: str | None = None) -> list[Message]:
    try:
        card = build_schedule_card(await schedule_artifacts(app_state["assistant"], user_id, thread_id))
    except Exception:
        logger.warning("Failed to build schedule card", exc_info=True)
        return []
    return [card] if card else []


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


def _today() -> date:
    return datetime.now(ZoneInfo(settings.timezone)).date()


def _picked_date_question(event: PostbackEvent) -> str | None:
    picked_day = parse_day_data(event.postback.data or "")
    if picked_day:
        return PICKED_DATE_QUESTION.format(date=picked_day.isoformat())
    picked_date = (event.postback.params or {}).get("date")
    if event.postback.data != PICK_DATE_DATA or not picked_date:
        return None
    return PICKED_DATE_QUESTION.format(date=picked_date)


def _requested_month(event) -> tuple[int, int] | None:
    if not isinstance(event, PostbackEvent):
        return None
    return parse_month_data(event.postback.data or "", _today())


async def _reply_with_month_picker(reply_token: str, user_id: str, year: int, month: int) -> None:
    try:
        artifact = await asyncio.to_thread(schedule_artifact, app_state["services"], user_id, *month_range(year, month))
        event_days = {date.fromisoformat(event["start_date"]) for event in artifact["events"]}
    except GoogleNotAuthorizedError:
        event_days = set()
    await _send(reply_token, user_id, "", leading=[build_month_picker(year, month, _today(), event_days)])


async def _read_event_input(event: MessageEvent | PostbackEvent) -> tuple[str, bytes | None]:
    if isinstance(event, PostbackEvent):
        return _picked_date_question(event) or "", None
    if isinstance(event.message, ImageMessageContent):
        content = await app_state["line_blob_api"].get_message_content(event.message.id)
        return "", bytes(content)
    return event.message.text.strip(), None


def _is_handled_event(event) -> bool:
    if event.source.type != "user":
        return False
    if isinstance(event, MessageEvent):
        return isinstance(event.message, (TextMessageContent, ImageMessageContent))
    if isinstance(event, PostbackEvent):
        return _picked_date_question(event) is not None or _requested_month(event) is not None
    return False


async def _handle_user_event(event: MessageEvent | PostbackEvent) -> None:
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
        requested_month = _requested_month(event)
        if requested_month:
            await _reply_with_month_picker(event.reply_token, user_id, *requested_month)
            return
        try:
            text, image = await _read_event_input(event)
        except Exception:
            logger.exception("Failed to download LINE message content")
            await _send(event.reply_token, user_id, "抱歉，我讀不到這張圖片，可以再傳一次嗎？")
            return
        if image is None and text == HELP_TEXT:
            await _send(event.reply_token, user_id, HELP_REPLY)
            return
        schedule_range = _menu_schedule_range(text) if image is None else None
        if schedule_range and await _reply_with_schedule(event.reply_token, user_id, schedule_range):
            return
        reply = await _answer(_user_context(user_id), text, image)
        try:
            awaiting_confirmation = await has_pending_action(app_state["assistant"], user_id)
        except Exception:
            logger.warning("Failed to check pending confirmation", exc_info=True)
            awaiting_confirmation = False
        quick_reply = CONFIRMATION_QUICK_REPLY if awaiting_confirmation else None
        await _send(event.reply_token, user_id, reply, quick_reply, await _schedule_cards(user_id))


@app.post("/callback")
async def callback(request: Request, x_line_signature: str = Header(...)):
    body = (await request.body()).decode("utf-8")
    try:
        events = parser.parse(body, x_line_signature)
    except InvalidSignatureError:
        raise HTTPException(status_code=400, detail="Invalid signature")
    await asyncio.gather(*(_handle_user_event(event) for event in events if _is_handled_event(event)))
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
        await _push(user_id, briefing, leading=await _schedule_cards(user_id, thread_id))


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
