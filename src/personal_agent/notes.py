from datetime import datetime
from zoneinfo import ZoneInfo

from langchain.tools import ToolRuntime, tool
from langchain_core.tools import BaseTool

from personal_agent.context import UserContext
from personal_agent.services import Services
from personal_agent.storage import Note

NOTE_KINDS = {"todo", "memo"}


def _format_note(note: Note) -> str:
    status = "✓ " if note.done else ""
    due = f"（期限 {note.due_date}）" if note.due_date else ""
    label = "待辦" if note.kind == "todo" else "備忘"
    return f"#{note.number} [{label}] {status}{note.content}{due}，建立於 {note.created_at[:10]}"


def _sort_key(note: Note) -> tuple:
    return (note.done, note.due_date is None, note.due_date or "", note.number)


def build_note_tools(services: Services) -> list[BaseTool]:
    notes = services.storage.notes
    timezone = services.settings.timezone

    @tool
    def add_note(content: str, runtime: ToolRuntime[UserContext], kind: str = "memo", due_date: str = "") -> str:
        """Save something the user wants to remember. kind is "todo" for tasks to do or "memo" for information to remember. due_date is optional, format YYYY-MM-DD."""
        if kind not in NOTE_KINDS:
            return "kind 只能是 todo 或 memo。"
        created_at = datetime.now(ZoneInfo(timezone)).isoformat(timespec="minutes")
        number = notes.add(runtime.context.user_id, kind, content.strip(), due_date or None, created_at)
        return f"已記下 #{number}：{content.strip()}"

    @tool
    def list_notes(runtime: ToolRuntime[UserContext], kind: str = "all", include_done: bool = False, keyword: str = "") -> str:
        """List the user's saved todos and memos. kind is "todo", "memo" or "all". Use keyword to search note content."""
        matched = [
            note
            for note in notes.list(runtime.context.user_id)
            if (kind not in NOTE_KINDS or note.kind == kind)
            and (include_done or not note.done)
            and (not keyword or keyword in note.content)
        ]
        if not matched:
            return "目前沒有符合的備忘或待辦。"
        return "\n".join(_format_note(note) for note in sorted(matched, key=_sort_key))

    @tool
    def complete_note(note_id: int, runtime: ToolRuntime[UserContext]) -> str:
        """Mark a todo as done by its id (the number after #)."""
        return f"#{note_id} 已完成。" if notes.set_done(runtime.context.user_id, note_id) else f"找不到 #{note_id}。"

    @tool
    def delete_note(note_id: int, runtime: ToolRuntime[UserContext]) -> str:
        """Delete a todo or memo by its id. Only use when the user explicitly asks to delete it."""
        return f"#{note_id} 已刪除。" if notes.delete(runtime.context.user_id, note_id) else f"找不到 #{note_id}。"

    return [add_note, list_notes, complete_note, delete_note]
