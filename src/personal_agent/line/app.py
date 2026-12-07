import asyncio
import hmac
import logging
from collections import defaultdict
from contextlib import AsyncExitStack, asynccontextmanager
from collections.abc import Awaitable
from dataclasses import dataclass, field
from datetime import date, datetime
from inspect import isawaitable
from typing import TypeVar
from zoneinfo import ZoneInfo

import aiohttp
import uvicorn
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import RedirectResponse
from langgraph.checkpoint.base import BaseCheckpointSaver
from linebot.v3.exceptions import InvalidSignatureError
from linebot.v3.messaging import (
    ApiException,
    AsyncApiClient,
    AsyncMessagingApi,
    AsyncMessagingApiBlob,
    Configuration,
    PushMessageRequest,
    QuickReply,
    ReplyMessageRequest,
    ShowLoadingAnimationRequest,
)
from linebot.v3.messaging.models.message import Message
from linebot.v3.webhook import WebhookParser, WebhookPayload
from linebot.v3.webhooks import (
    Event,
    FollowEvent,
    ImageMessageContent,
    MessageEvent,
    PostbackEvent,
    TextMessageContent,
    UserSource,
)

from personal_agent.accounts.google_auth import GoogleNotAuthorizedError
from personal_agent.accounts.service import AccountLinkError
from personal_agent.graph import (
    Assistant,
    Reply,
    TurnStart,
    after_account_linked,
    ask,
    begin_turn,
    build_assistant,
    daily_briefing,
    reset_conversation,
    welcome,
)
from personal_agent.graph.shortcuts import picked_date_question
from personal_agent.config import load_settings
from personal_agent.context import UserContext
from personal_agent.line.calendar_picker import build_month_picker, month_range, parse_day_data, parse_month_data
from personal_agent.line.messages import (
    ACCOUNT_LINKED_PUSH,
    AGENT_ERROR_REPLY,
    CONFIRMATION_QUICK_REPLY,
    HELP_COMMANDS,
    HELP_REPLY,
    IMAGE_DOWNLOAD_ERROR_REPLY,
    NOT_INVITED_REPLY,
    RELOAD_REPLY,
    RESET_REPLY,
    result_page,
    suggestion_quick_reply,
    to_line_messages,
)
from personal_agent.line.pages import HOME_BODY, PRIVACY_BODY, TERMS_BODY, static_page
from personal_agent.line.schedule_card import build_schedule_card
from personal_agent.services import Services, build_services
from personal_agent.storage.factory import build_checkpointer
from personal_agent.tools.accounts import daily_briefing_enabled
from personal_agent.tools.google_calendar import schedule_artifact

LOADING_ANIMATION_SECONDS = 60
MESSAGE_GATHER_SECONDS = 2.0
RESET_COMMANDS = {"/reset", "重新開始"}
RELOAD_COMMANDS = {"/reload"}
LINE_API_ERRORS = (ApiException, aiohttp.ClientError, asyncio.TimeoutError)

logger = logging.getLogger(__name__)
settings = load_settings()
parser = WebhookParser(settings.line_channel_secret)
user_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
ResultT = TypeVar("ResultT")


async def _line_call(result: ResultT | Awaitable[ResultT]) -> ResultT:
    if isawaitable(result):
        return await result
    return result


@dataclass
class PendingTurn:
    texts: list[str] = field(default_factory=list)
    image: bytes | None = None
    reply_token: str | None = None
    start: TurnStart | None = None
    task: asyncio.Task | None = None


pending_turns: dict[str, PendingTurn] = {}


@dataclass
class Runtime:
    services: Services
    checkpointer: BaseCheckpointSaver
    line_api: AsyncMessagingApi
    line_blob_api: AsyncMessagingApiBlob
    assistant: Assistant


_runtime: Runtime | None = None


def runtime() -> Runtime:
    if _runtime is None:
        raise RuntimeError("The LINE app has not started yet")
    return _runtime


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global _runtime
    services = build_services(settings)
    checkpointer = build_checkpointer(settings)
    async with AsyncExitStack() as stack:
        api_client = await stack.enter_async_context(
            AsyncApiClient(Configuration(access_token=settings.line_channel_access_token))
        )
        _runtime = Runtime(
            services=services,
            checkpointer=checkpointer,
            line_api=AsyncMessagingApi(api_client),
            line_blob_api=AsyncMessagingApiBlob(api_client),
            assistant=await build_assistant(services, checkpointer),
        )
        yield
        _runtime = None


app = FastAPI(lifespan=lifespan)


def _today() -> date:
    return datetime.now(ZoneInfo(settings.timezone)).date()


def _user_context(user_id: str) -> UserContext:
    return UserContext(user_id=user_id, is_owner=settings.is_owner(user_id))


async def _push(user_id: str, text: str, quick_reply: QuickReply | None = None, leading: list[Message] | None = None) -> None:
    messages = to_line_messages(text, quick_reply, leading)
    await _line_call(runtime().line_api.push_message(PushMessageRequest(to=user_id, messages=messages)))


async def _send(
    reply_token: str | None,
    user_id: str,
    text: str,
    quick_reply: QuickReply | None = None,
    leading: list[Message] | None = None,
) -> None:
    if reply_token:
        messages = to_line_messages(text, quick_reply, leading)
        try:
            await _line_call(runtime().line_api.reply_message(ReplyMessageRequest(replyToken=reply_token, messages=messages)))
            return
        except LINE_API_ERRORS as error:
            logger.warning("Reply failed, falling back to push message: %r", error)
    await _push(user_id, text, quick_reply, leading)


async def _show_loading(user_id: str) -> None:
    try:
        await _line_call(
            runtime().line_api.show_loading_animation(
                ShowLoadingAnimationRequest(chatId=user_id, loadingSeconds=LOADING_ANIMATION_SECONDS)
            )
        )
    except LINE_API_ERRORS as error:
        logger.warning("Failed to show loading animation: %r", error)


async def _reply_with_month_picker(reply_token: str | None, user_id: str, year: int, month: int) -> None:
    try:
        artifact = await asyncio.to_thread(schedule_artifact, runtime().services, user_id, *month_range(year, month))
        event_days = {date.fromisoformat(event["start_date"]) for event in artifact["events"]}
    except GoogleNotAuthorizedError:
        event_days = set()
    await _send(reply_token, user_id, "", leading=[build_month_picker(year, month, _today(), event_days)])


def _schedule_cards(reply: Reply) -> list[Message]:
    cards: list[Message] = []
    card = build_schedule_card(reply.schedule) if reply.schedule else None
    if card is not None:
        cards.append(card)
    return cards


async def _answer(user: UserContext, text: str, image: bytes | None = None, start: TurnStart | None = None) -> Reply:
    state = runtime()
    if image is None and text in RESET_COMMANDS:
        await reset_conversation(state.assistant, user.user_id)
        return Reply(text=RESET_REPLY)
    if image is None and text in RELOAD_COMMANDS and user.is_owner:
        state.assistant = await build_assistant(state.services, state.checkpointer)
        return Reply(text=RELOAD_REPLY)
    try:
        return await ask(state.assistant, user, text, image=image, start=start)
    except Exception as error:
        logger.error("Agent failed", exc_info=error)
        return Reply(text=AGENT_ERROR_REPLY)


def _picked_date_question(event: PostbackEvent) -> str | None:
    picked_day = parse_day_data(event.postback.data or "")
    return picked_date_question(picked_day) if picked_day else None


def _requested_month(event: Event) -> tuple[int, int] | None:
    if not isinstance(event, PostbackEvent):
        return None
    return parse_month_data(event.postback.data or "", _today())


def _supported_user_id(event: Event) -> str | None:
    source = getattr(event, "source", None)
    if not isinstance(source, UserSource) or not source.user_id:
        return None
    if isinstance(event, MessageEvent) and isinstance(event.message, (TextMessageContent, ImageMessageContent)):
        return source.user_id
    if isinstance(event, PostbackEvent) and (_picked_date_question(event) or _requested_month(event)):
        return source.user_id
    if isinstance(event, FollowEvent):
        return source.user_id
    return None


def _quick_reply(reply: Reply) -> QuickReply | None:
    if reply.awaiting_confirmation:
        return CONFIRMATION_QUICK_REPLY
    return suggestion_quick_reply(reply.suggestions)


async def _handle_follow(event: FollowEvent, user_id: str) -> None:
    if user_id not in settings.line_allowed_user_ids:
        logger.warning("Follow from uninvited LINE user %s", user_id)
        await _send(event.reply_token, user_id, NOT_INVITED_REPLY.format(user_id=user_id))
        return
    async with user_locks[user_id]:
        try:
            reply = await welcome(runtime().assistant, _user_context(user_id))
        except Exception as error:
            logger.error("Welcome flow failed", exc_info=error)
            return
        await _send(event.reply_token, user_id, reply.text, _quick_reply(reply))


async def _read_event_input(event: MessageEvent | PostbackEvent) -> tuple[str, bytes | None]:
    if isinstance(event, PostbackEvent):
        return _picked_date_question(event) or "", None
    if isinstance(event.message, ImageMessageContent):
        content = await _line_call(runtime().line_blob_api.get_message_content(event.message.id))
        return "", bytes(content)
    if isinstance(event.message, TextMessageContent):
        return event.message.text.strip(), None
    return "", None


async def _handle_user_event(event: MessageEvent | PostbackEvent, user_id: str) -> None:
    reply_token = event.reply_token
    if user_id not in settings.line_allowed_user_ids:
        logger.warning("Rejected message from LINE user %s", user_id)
        await _send(reply_token, user_id, NOT_INVITED_REPLY.format(user_id=user_id))
        return
    await _show_loading(user_id)
    requested_month = _requested_month(event)
    if requested_month:
        await _reply_with_month_picker(reply_token, user_id, *requested_month)
        return
    try:
        text, image = await _read_event_input(event)
    except LINE_API_ERRORS as error:
        logger.error("Failed to download LINE message content: %r", error)
        await _send(reply_token, user_id, IMAGE_DOWNLOAD_ERROR_REPLY)
        return
    if image is None and text in HELP_COMMANDS:
        await _send(reply_token, user_id, HELP_REPLY)
        return
    await _gather_and_answer(user_id, reply_token, text, image)


async def _gather_and_answer(user_id: str, reply_token: str | None, text: str, image: bytes | None) -> None:
    turn = pending_turns.setdefault(user_id, PendingTurn())
    if text:
        turn.texts.append(text)
    if image is not None:
        turn.image = image
    turn.reply_token = reply_token
    if turn.task is not None and not turn.task.done():
        turn.task.cancel()
    task = asyncio.create_task(_answer_turn(user_id, turn))
    turn.task = task
    await asyncio.wait({task})


async def _answer_turn(user_id: str, turn: PendingTurn) -> None:
    await asyncio.sleep(MESSAGE_GATHER_SECONDS)
    user = _user_context(user_id)
    async with user_locks[user_id]:
        if turn.start is None:
            turn.start = await begin_turn(runtime().assistant, user_id)
        reply_token = turn.reply_token
        reply = await _answer(user, "\n".join(turn.texts), turn.image, start=turn.start)
        if pending_turns.get(user_id) is turn:
            del pending_turns[user_id]
    await _send(reply_token, user_id, reply.text, _quick_reply(reply), _schedule_cards(reply))


@app.post("/callback")
async def callback(request: Request, x_line_signature: str = Header(...)):
    body = (await request.body()).decode("utf-8")
    try:
        payload = parser.parse(body, x_line_signature, as_payload=True)
    except InvalidSignatureError:
        raise HTTPException(status_code=400, detail="Invalid signature")
    if not isinstance(payload, WebhookPayload):
        raise HTTPException(status_code=400, detail="Invalid payload")
    handlers = []
    for event in payload.events or []:
        user_id = _supported_user_id(event)
        if user_id and isinstance(event, FollowEvent):
            handlers.append(_handle_follow(event, user_id))
        elif user_id and isinstance(event, (MessageEvent, PostbackEvent)):
            handlers.append(_handle_user_event(event, user_id))
    await asyncio.gather(*handlers)
    return "OK"


@app.get("/connect/{state_token}")
async def start_account_link(state_token: str):
    try:
        authorization_url = await asyncio.to_thread(runtime().services.accounts.authorization_redirect, state_token)
    except AccountLinkError as error:
        return result_page("連結失效", str(error), status_code=410)
    return RedirectResponse(authorization_url, status_code=302)


@app.get("/oauth/{connector_id}/callback")
async def finish_account_link(connector_id: str, state: str = "", code: str = "", error: str = ""):
    if error or not code or not state:
        return result_page("沒有完成連結", "你取消了授權，或授權過程中斷。可以回 LINE 再要一次連結。", status_code=400)
    accounts = runtime().services.accounts
    try:
        user_id, account_label = await asyncio.to_thread(accounts.complete_link, connector_id, state, code)
    except AccountLinkError as link_error:
        return result_page("連結失效", str(link_error), status_code=410)
    except Exception as link_error:
        logger.error("Account linking failed for connector %s", connector_id, exc_info=link_error)
        return result_page("連結失敗", "授權時發生錯誤，請回 LINE 再試一次。", status_code=500)
    display_name = accounts.connectors[connector_id].display_name
    try:
        follow_up = await after_account_linked(runtime().assistant, _user_context(user_id))
        if follow_up is None:
            await _push(user_id, ACCOUNT_LINKED_PUSH.format(display_name=display_name, account_label=account_label))
        else:
            await _push(user_id, follow_up.text, _quick_reply(follow_up))
    except LINE_API_ERRORS as push_error:
        logger.warning("Failed to push link confirmation: %r", push_error)
    return result_page("連結成功 🎉", f"已連結 {account_label}。可以關掉這個頁面，回到 LINE 繼續使用。")


async def _push_daily_briefing(user_id: str) -> None:
    async with user_locks[user_id]:
        reply = await daily_briefing(runtime().assistant, _user_context(user_id))
        await _push(user_id, reply.text, leading=_schedule_cards(reply))


@app.post("/tasks/daily-briefing")
async def run_daily_briefing(x_task_token: str = Header(default="")):
    if not settings.task_token or not hmac.compare_digest(x_task_token, settings.task_token):
        raise HTTPException(status_code=403, detail="Forbidden")
    services = runtime().services
    recipients = [
        user_id
        for user_id in settings.line_allowed_user_ids
        if await asyncio.to_thread(daily_briefing_enabled, services, user_id)
    ]
    results = await asyncio.gather(*(_push_daily_briefing(user_id) for user_id in recipients), return_exceptions=True)
    failures = [result for result in results if isinstance(result, BaseException)]
    for failure in failures:
        logger.error("Daily briefing failed", exc_info=failure)
    return {"sent": len(results) - len(failures), "failed": len(failures)}


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/")
async def home_page():
    return static_page("首頁", HOME_BODY)


@app.get("/privacy")
async def privacy_page():
    return static_page("隱私權政策", PRIVACY_BODY)


@app.get("/terms")
async def terms_page():
    return static_page("服務條款", TERMS_BODY)


def main() -> None:
    logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
    if not settings.line_channel_secret or not settings.line_channel_access_token:
        raise SystemExit("請在 .env 設定 LINE_CHANNEL_SECRET 與 LINE_CHANNEL_ACCESS_TOKEN")
    if not settings.line_allowed_user_ids:
        logger.warning("LINE_ALLOWED_USER_IDS 是空的，所有人都會被拒絕；傳訊息給 bot 即可看到自己的 user id。")
    uvicorn.run(app, host=settings.server_host, port=settings.server_port)


if __name__ == "__main__":
    main()
