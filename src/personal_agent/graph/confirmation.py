import json
from collections.abc import Callable, Iterable

from googleapiclient.errors import HttpError
from langchain_core.messages import ToolCall
from langgraph.types import Interrupt

from personal_agent.accounts.google_auth import GoogleNotAuthorizedError
from personal_agent.services import Services
from personal_agent.tools.google_calendar import describe_event_period, describe_existing_event

ACTIONS_REQUIRING_CONFIRMATION = frozenset(
    {
        "create_calendar_event",
        "update_calendar_event",
        "delete_calendar_event",
        "send_email",
        "disconnect_account",
    }
)
APPROVAL_WORDS = {"好", "好的", "好啊", "好喔", "確定", "確認", "是", "對", "可以", "ok", "okay", "yes", "y", "沒問題", "新增", "麻煩了", "👍"}
TRAILING_PUNCTUATION = " \t\n。！!～~，,.？?"
EMAIL_BODY_PREVIEW_CHARS = 500
ARGUMENT_PREVIEW_CHARS = 300
CONFIRMATION_FOOTER = "回「好」就執行，或直接告訴我要改什麼、或說「取消」。"

ActionDescriber = Callable[[Services, str, dict], str]


def is_approval(text: str) -> bool:
    return text.strip().strip(TRAILING_PUNCTUATION).lower() in APPROVAL_WORDS


def needs_confirmation(tool_call: ToolCall, extra_actions: frozenset[str] = frozenset()) -> bool:
    return tool_call["name"] in ACTIONS_REQUIRING_CONFIRMATION or tool_call["name"] in extra_actions


def action_requests(tool_calls: Iterable[ToolCall], extra_actions: frozenset[str] = frozenset()) -> list[dict]:
    return [
        {"name": call["name"], "args": call["args"]} for call in tool_calls if needs_confirmation(call, extra_actions)
    ]


def rejection_note(reply_text: str) -> str:
    return f"使用者沒有同意執行，他回覆：「{reply_text}」。如果他想修改，就依照他的意思重新提議；如果他想取消，就簡短確認已取消。"


def pending_action_requests(interrupts: Iterable[Interrupt]) -> list[dict]:
    return [action for interrupt in interrupts for action in interrupt.value["action_requests"]]


def confirmation_message(services: Services, user_id: str, interrupts: Iterable[Interrupt]) -> str:
    descriptions = [_describe_action(services, user_id, action) for action in pending_action_requests(interrupts)]
    return "\n\n".join([*descriptions, CONFIRMATION_FOOTER])


def _period_label(start: str, end: str) -> str:
    try:
        return describe_event_period(start, end)
    except ValueError:
        return f"{start} – {end}"


def _existing_event(services: Services, user_id: str, args: dict) -> str:
    try:
        return describe_existing_event(services, user_id, args.get("calendar_id") or "primary", args["event_id"])
    except (GoogleNotAuthorizedError, HttpError, OSError):
        return f"・行程 ID：{args.get('event_id', '')}（讀取詳細內容失敗）"


def _optional_lines(args: dict, labels: dict[str, str]) -> list[str]:
    return [f"・{label}：{args[key]}" for key, label in labels.items() if args.get(key)]


def _describe_create_event(_services: Services, _user_id: str, args: dict) -> str:
    lines = [
        f"・標題：{args.get('title', '')}",
        f"・時間：{_period_label(args.get('start', ''), args.get('end', ''))}",
        *_optional_lines(args, {"location": "地點", "description": "備註"}),
    ]
    return "要幫你新增這個行程嗎？\n" + "\n".join(lines)


def _describe_update_event(services: Services, user_id: str, args: dict) -> str:
    changes = _optional_lines(args, {"title": "標題改成"})
    if args.get("start"):
        changes.append(f"・時間改成：{_period_label(args['start'], args.get('end', ''))}")
    changes += _optional_lines(args, {"location": "地點改成", "description": "備註改成"})
    return f"要修改這個行程嗎？\n{_existing_event(services, user_id, args)}\n\n修改內容：\n" + "\n".join(changes)


def _describe_delete_event(services: Services, user_id: str, args: dict) -> str:
    return "要刪除這個行程嗎？\n" + _existing_event(services, user_id, args)


def _describe_send_email(_services: Services, _user_id: str, args: dict) -> str:
    body = args.get("body", "")
    preview = body if len(body) <= EMAIL_BODY_PREVIEW_CHARS else body[:EMAIL_BODY_PREVIEW_CHARS] + "…"
    verb = "回覆" if args.get("reply_to_message_id") else "寄出"
    return f"要{verb}這封信嗎？\n・收件者：{args.get('to', '')}\n・主旨：{args.get('subject', '')}\n・內容：\n{preview}"


def _describe_disconnect(services: Services, _user_id: str, args: dict) -> str:
    connector_id = args.get("connector_id", "")
    connector = services.accounts.connectors.get(connector_id)
    display_name = connector.display_name if connector else connector_id
    return f"要取消連結 {display_name} 嗎？\n取消後我就不能再幫你使用這個帳號，授權也會一併刪除。"


def _describe_generic(name: str, args: dict) -> str:
    preview = json.dumps(args, ensure_ascii=False)[:ARGUMENT_PREVIEW_CHARS]
    return f"要執行「{name}」嗎？\n・內容：{preview}"


ACTION_DESCRIBERS: dict[str, ActionDescriber] = {
    "create_calendar_event": _describe_create_event,
    "update_calendar_event": _describe_update_event,
    "delete_calendar_event": _describe_delete_event,
    "send_email": _describe_send_email,
    "disconnect_account": _describe_disconnect,
}


def _describe_action(services: Services, user_id: str, action: dict) -> str:
    describer = ACTION_DESCRIBERS.get(action["name"])
    if describer is None:
        return _describe_generic(action["name"], action["args"])
    return describer(services, user_id, action["args"])
