import asyncio
import base64
import json
import logging
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from langchain.agents import create_agent
from langchain.agents.middleware import (
    AgentMiddleware,
    HumanInTheLoopMiddleware,
    ModelFallbackMiddleware,
    SummarizationMiddleware,
)
from langchain_anthropic import ChatAnthropic
from langchain_anthropic.middleware import AnthropicPromptCachingMiddleware
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage
from langchain_google_genai import ChatGoogleGenerativeAI
from langgraph.types import Checkpointer, Command

from personal_agent.access import AccessControlMiddleware
from personal_agent.account_tools import build_account_tools
from personal_agent.config import Settings
from personal_agent.context import UserContext
from personal_agent.expenses import build_expense_tools
from personal_agent.gmail import build_gmail_tools
from personal_agent.google_calendar import build_calendar_tools, describe_event_period, describe_existing_event
from personal_agent.knowledge import build_knowledge_tools
from personal_agent.mcp_tools import load_mcp_toolset
from personal_agent.notes import build_note_tools
from personal_agent.services import Services
from personal_agent.skills import build_skill_tools, discover_skills, render_skill_index
from personal_agent.weather import build_weather_tools

logger = logging.getLogger(__name__)

SYSTEM_PROMPT_FILE = "system.md"
SKILL_INDEX_PLACEHOLDER = "{{skill_index}}"
GEMINI_TIMEOUT_SECONDS = 15
GEMINI_MAX_RETRIES = 0
WEEKDAY_NAMES = ["一", "二", "三", "四", "五", "六", "日"]
BUILT_IN_ACTIONS_REQUIRING_CONFIRMATION = {
    "create_calendar_event",
    "update_calendar_event",
    "delete_calendar_event",
    "send_email",
    "disconnect_account",
}
EMAIL_BODY_PREVIEW_CHARS = 500
MAX_ARGUMENT_PREVIEW_CHARS = 300
APPROVAL_WORDS = {"好", "好的", "好啊", "好喔", "確定", "確認", "是", "對", "可以", "ok", "okay", "yes", "y", "沒問題", "新增", "麻煩了", "👍"}
TRAILING_PUNCTUATION = " \t\n。！!～~，,.？?"
SUMMARY_TRIGGER_MESSAGES = 60
SUMMARY_KEEP_MESSAGES = 20
SUMMARY_PROMPT = """請把下面這段對話整理成給助理自己看的筆記，讓它之後能接著對話。用繁體中文、條列：
・使用者是誰、在意什麼、提過的偏好
・談過的事情與結論
・還沒完成、使用者在等的事情
只輸出筆記本身。

<messages>
{messages}
</messages>"""
IMAGE_READING_PROMPT = (
    "請仔細看這張圖片，用繁體中文完整描述內容，並逐字抄下圖片中所有文字，"
    "特別是日期、時間、地點、金額、店名、品項。看不清楚的地方直接寫「看不清楚」。只輸出描述，不要給建議。"
)


@dataclass(frozen=True)
class Assistant:
    graph: object
    services: Services
    image_readers: tuple[BaseChatModel, ...]


def build_system_prompt(settings: Settings, include_owner_only: bool) -> str:
    template = (settings.prompts_dir / SYSTEM_PROMPT_FILE).read_text(encoding="utf-8")
    skill_index = render_skill_index(discover_skills(settings.skills_dir, include_owner_only=include_owner_only))
    return template.replace(SKILL_INDEX_PLACEHOLDER, skill_index)


def _build_gemini(model_name: str) -> ChatGoogleGenerativeAI:
    return ChatGoogleGenerativeAI(
        model=model_name,
        max_output_tokens=8192,
        timeout=GEMINI_TIMEOUT_SECONDS,
        max_retries=GEMINI_MAX_RETRIES,
    )


def _build_models(settings: Settings) -> tuple[BaseChatModel, list[AgentMiddleware], tuple[BaseChatModel, ...]]:
    if settings.llm_provider == "anthropic":
        model = ChatAnthropic(
            model=settings.model,
            max_tokens=16000,
            betas=["server-side-fallback-2026-07-01"],
            model_kwargs={"fallbacks": "default"},
        )
        return model, [AnthropicPromptCachingMiddleware()], (model,)
    primary = _build_gemini(settings.model)
    fallbacks = tuple(_build_gemini(name) for name in settings.fallback_models)
    middleware: list[AgentMiddleware] = [ModelFallbackMiddleware(*fallbacks)] if fallbacks else []
    return primary, middleware, (primary, *fallbacks)


async def build_assistant(services: Services, checkpointer: Checkpointer) -> Assistant:
    settings = services.settings
    model, provider_middleware, all_models = _build_models(settings)
    mcp_toolset = await load_mcp_toolset(settings.mcp_config_file)
    knowledge_tools = build_knowledge_tools(settings)
    owner_only_tools = {tool.name for tool in knowledge_tools} | {tool.name for tool in mcp_toolset.tools}
    tools = [
        *build_account_tools(services),
        *build_calendar_tools(services),
        *build_gmail_tools(services),
        *build_note_tools(services),
        *build_expense_tools(services),
        *build_weather_tools(settings),
        *build_skill_tools(settings.skills_dir),
        *knowledge_tools,
        *mcp_toolset.tools,
    ]
    actions_requiring_confirmation = BUILT_IN_ACTIONS_REQUIRING_CONFIRMATION | mcp_toolset.tools_requiring_confirmation
    graph = create_agent(
        model,
        tools,
        system_prompt=build_system_prompt(settings, include_owner_only=True),
        checkpointer=checkpointer,
        context_schema=UserContext,
        middleware=[
            AccessControlMiddleware(owner_only_tools, build_system_prompt(settings, include_owner_only=False)),
            HumanInTheLoopMiddleware(
                interrupt_on={name: {"allowed_decisions": ["approve", "reject"]} for name in actions_requiring_confirmation}
            ),
            SummarizationMiddleware(
                model=all_models[-1] if all_models else model,
                trigger=("messages", SUMMARY_TRIGGER_MESSAGES),
                keep=("messages", SUMMARY_KEEP_MESSAGES),
                summary_prompt=SUMMARY_PROMPT,
            ),
            *provider_middleware,
        ],
    )
    return Assistant(graph=graph, services=services, image_readers=all_models or (model,))


def thread_id_for(user_id: str) -> str:
    return f"line-{user_id}"


def _current_time_note(settings: Settings) -> str:
    now = datetime.now(ZoneInfo(settings.timezone))
    return f"[現在時間：{now:%Y-%m-%d %H:%M} 星期{WEEKDAY_NAMES[now.weekday()]}，時區 {settings.timezone}]"


def _is_approval(text: str) -> bool:
    return text.strip().strip(TRAILING_PUNCTUATION).lower() in APPROVAL_WORDS


def _describe_new_event(args: dict) -> list[str]:
    try:
        when = describe_event_period(args.get("start", ""), args.get("end", ""))
    except ValueError:
        when = f"{args.get('start', '')} – {args.get('end', '')}"
    lines = [f"・標題：{args.get('title', '')}", f"・時間：{when}"]
    if args.get("location"):
        lines.append(f"・地點：{args['location']}")
    if args.get("description"):
        lines.append(f"・備註：{args['description']}")
    return lines


def _describe_existing(services: Services, user_id: str, args: dict) -> str:
    try:
        return describe_existing_event(services, user_id, args.get("calendar_id") or "primary", args["event_id"])
    except Exception:
        return f"・行程 ID：{args.get('event_id', '')}（讀取詳細內容失敗）"


def _describe_action(services: Services, user_id: str, action: dict) -> str:
    name, args = action["name"], action["args"]
    if name == "create_calendar_event":
        return "要幫你新增這個行程嗎？\n" + "\n".join(_describe_new_event(args))
    if name == "send_email":
        body = args.get("body", "")
        preview = body if len(body) <= EMAIL_BODY_PREVIEW_CHARS else body[:EMAIL_BODY_PREVIEW_CHARS] + "…"
        kind = "回覆" if args.get("reply_to_message_id") else "寄出"
        return f"要{kind}這封信嗎？\n・收件者：{args.get('to', '')}\n・主旨：{args.get('subject', '')}\n・內容：\n{preview}"
    if name == "delete_calendar_event":
        return "要刪除這個行程嗎？\n" + _describe_existing(services, user_id, args)
    if name == "disconnect_account":
        connector = services.accounts.connectors.get(args.get("connector_id", ""))
        display_name = connector.display_name if connector else args.get("connector_id", "")
        return f"要取消連結 {display_name} 嗎？\n取消後我就不能再幫你使用這個帳號，授權也會一併刪除。"
    if name == "update_calendar_event":
        changes = []
        if args.get("title"):
            changes.append(f"・標題改成：{args['title']}")
        if args.get("start"):
            try:
                changes.append(f"・時間改成：{describe_event_period(args['start'], args.get('end', ''))}")
            except ValueError:
                changes.append(f"・時間改成：{args['start']} – {args.get('end', '')}")
        if args.get("location"):
            changes.append(f"・地點改成：{args['location']}")
        if args.get("description"):
            changes.append(f"・備註改成：{args['description']}")
        return "要修改這個行程嗎？\n" + _describe_existing(services, user_id, args) + "\n\n修改內容：\n" + "\n".join(changes)
    preview = json.dumps(args, ensure_ascii=False)[:MAX_ARGUMENT_PREVIEW_CHARS]
    return f"要執行「{name}」嗎？\n・內容：{preview}"


def _confirmation_message(services: Services, user_id: str, interrupts) -> str:
    actions = [action for interrupt in interrupts for action in interrupt.value["action_requests"]]
    body = "\n\n".join(_describe_action(services, user_id, action) for action in actions)
    return f"{body}\n\n回「好」就執行，或直接告訴我要改什麼、或說「取消」。"


async def _pending_action_count(assistant: Assistant, config: dict) -> int:
    snapshot = await assistant.graph.aget_state(config)
    return sum(len(interrupt.value["action_requests"]) for interrupt in snapshot.interrupts)


async def has_pending_action(assistant: Assistant, user_id: str) -> bool:
    return await _pending_action_count(assistant, {"configurable": {"thread_id": thread_id_for(user_id)}}) > 0


SCHEDULE_LISTING_TOOL = "list_calendar_events"


async def schedule_artifacts(assistant: Assistant, user_id: str, thread_id: str | None = None) -> list[dict]:
    snapshot = await assistant.graph.aget_state({"configurable": {"thread_id": thread_id or thread_id_for(user_id)}})
    if snapshot.interrupts:
        return []
    messages = snapshot.values.get("messages", [])
    last_user_index = max((index for index, message in enumerate(messages) if message.type == "human"), default=-1)
    tool_messages = [message for message in messages[last_user_index + 1 :] if message.type == "tool"]
    if any(message.name in BUILT_IN_ACTIONS_REQUIRING_CONFIRMATION for message in tool_messages):
        return []
    return [message.artifact for message in tool_messages if message.name == SCHEDULE_LISTING_TOOL and message.artifact]


async def _read_image(assistant: Assistant, image: bytes, mime_type: str) -> str:
    message = HumanMessage(
        content=[
            {"type": "text", "text": IMAGE_READING_PROMPT},
            {"type": "image", "base64": base64.b64encode(image).decode("ascii"), "mime_type": mime_type},
        ]
    )
    last_error: Exception | None = None
    for reader in assistant.image_readers:
        try:
            return (await reader.ainvoke([message])).text.strip()
        except Exception as error:
            last_error = error
            logger.warning("Image reading failed with one model, trying next: %r", error)
    raise RuntimeError("All models failed to read the image") from last_error


async def _prune_history(assistant: Assistant, thread_id: str) -> None:
    checkpointer = getattr(assistant.graph, "checkpointer", None)
    prune = getattr(checkpointer, "aprune", None)
    if prune is None:
        return
    try:
        await prune([thread_id], strategy="keep_latest")
    except NotImplementedError:
        return
    except Exception:
        logger.warning("Failed to prune old checkpoints", exc_info=True)


async def reset_conversation(assistant: Assistant, user_id: str) -> None:
    await assistant.graph.checkpointer.adelete_thread(thread_id_for(user_id))


async def ask(
    assistant: Assistant,
    user: UserContext,
    text: str,
    image: bytes | None = None,
    image_mime_type: str = "image/jpeg",
    thread_id: str | None = None,
) -> str:
    settings = assistant.services.settings
    thread_id = thread_id or thread_id_for(user.user_id)
    config = {"configurable": {"thread_id": thread_id}}
    pending_count = await _pending_action_count(assistant, config)
    if pending_count:
        if image is None and _is_approval(text):
            decision = {"type": "approve"}
        else:
            reply_text = text or "（使用者傳了一張圖片）"
            decision = {
                "type": "reject",
                "message": f"使用者沒有同意執行，他回覆：「{reply_text}」。如果他想修改，就依照他的意思重新提議；如果他想取消，就簡短確認已取消。",
            }
        payload = Command(resume={"decisions": [decision] * pending_count})
    else:
        content = f"{_current_time_note(settings)}\n{text}"
        if image is not None:
            description = await _read_image(assistant, image, image_mime_type)
            caption = text or "（沒有附文字）"
            content = f"{_current_time_note(settings)}\n{caption}\n\n[使用者傳了一張圖片，以下是圖片內容]\n{description}"
        payload = {"messages": [{"role": "user", "content": content}]}

    result = await assistant.graph.ainvoke(payload, config=config, context=user)
    await _prune_history(assistant, thread_id)
    if result.get("__interrupt__"):
        return await asyncio.to_thread(_confirmation_message, assistant.services, user.user_id, result["__interrupt__"])
    reply = result["messages"][-1]
    return reply.text.strip() or "（我這次沒有產生回覆，可以再問一次嗎？）"
