from collections import defaultdict
from datetime import date, datetime
from zoneinfo import ZoneInfo

from langchain.tools import ToolRuntime, tool
from langchain_core.tools import BaseTool

from personal_agent.context import UserContext
from personal_agent.services import Services

CATEGORIES = ("餐飲", "交通", "購物", "娛樂", "居家", "醫療", "學習", "其他")


def _format_amount(amount: float) -> str:
    return f"{amount:,.0f}" if amount == int(amount) else f"{amount:,.2f}"


def build_expense_tools(services: Services) -> list[BaseTool]:
    expenses = services.storage.expenses
    timezone = services.settings.timezone

    @tool
    def add_expense(amount: float, category: str, runtime: ToolRuntime[UserContext], note: str = "", spent_on: str = "") -> str:
        """Record an expense in TWD. category must be one of 餐飲, 交通, 購物, 娛樂, 居家, 醫療, 學習, 其他. spent_on is YYYY-MM-DD and defaults to today."""
        if amount <= 0:
            return "金額要大於 0。"
        if category not in CATEGORIES:
            category = "其他"
        try:
            spent_date = date.fromisoformat(spent_on) if spent_on else datetime.now(ZoneInfo(timezone)).date()
        except ValueError:
            return "日期格式錯誤，請用 YYYY-MM-DD。"
        created_at = datetime.now(ZoneInfo(timezone)).isoformat(timespec="minutes")
        number = expenses.add(runtime.context.user_id, spent_date, amount, category, note.strip(), created_at)
        return f"已記帳 #{number}：{spent_date:%m/%d} {category} {_format_amount(amount)} 元 {note.strip()}".strip()

    @tool
    def summarize_expenses(start_date: str, end_date: str, runtime: ToolRuntime[UserContext], category: str = "") -> str:
        """Summarize expenses between start_date and end_date (YYYY-MM-DD, inclusive): total, totals by category, and the individual records. Optionally filter by one category."""
        try:
            first_day, last_day = date.fromisoformat(start_date), date.fromisoformat(end_date)
        except ValueError:
            return "日期格式錯誤，請用 YYYY-MM-DD。"
        records = sorted(
            (record for record in expenses.list(runtime.context.user_id, first_day, last_day) if not category or record.category == category),
            key=lambda record: (record.spent_on, record.number),
        )
        if not records:
            return f"{start_date} 到 {end_date} 沒有記帳紀錄。"
        totals: dict[str, list[float]] = defaultdict(list)
        for record in records:
            totals[record.category].append(record.amount)
        total = sum(record.amount for record in records)
        lines = [f"總計 {_format_amount(total)} 元，共 {len(records)} 筆"]
        lines += [
            f"{name}：{_format_amount(sum(amounts))} 元（{len(amounts)} 筆）"
            for name, amounts in sorted(totals.items(), key=lambda item: -sum(item[1]))
        ]
        lines.append("明細：")
        lines += [
            f"#{record.number} {record.spent_on[5:]} {record.category} {_format_amount(record.amount)} {record.note}".rstrip()
            for record in records
        ]
        return "\n".join(lines)

    @tool
    def delete_expense(expense_id: int, runtime: ToolRuntime[UserContext]) -> str:
        """Delete an expense record by its id (the number after #). Only use when the user says a record is wrong or asks to remove it."""
        return f"#{expense_id} 已刪除。" if expenses.delete(runtime.context.user_id, expense_id) else f"找不到 #{expense_id}。"

    return [add_expense, summarize_expenses, delete_expense]
