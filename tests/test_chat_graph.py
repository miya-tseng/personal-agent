import asyncio
from dataclasses import dataclass, field

import pytest
from langchain_core.messages import AIMessage, HumanMessage

import personal_agent.tools.google_calendar as google_calendar
from personal_agent.accounts.google_auth import GoogleNotAuthorizedError
from personal_agent.context import UserContext
from personal_agent.graph import ask, begin_turn, daily_briefing, has_pending_action, reset_conversation
from personal_agent.graph.chat_nodes import SUMMARY_TRIGGER_MESSAGES
from personal_agent.graph.state import TurnContext, TurnInput
from personal_agent.tools.places import UserPlaces
from tests.conftest import Buddy
from tests.environment import FRIEND_ID, OWNER_ID

DENTIST = google_calendar.ScheduleEntry(
    event_id="e1",
    title="牙醫",
    start_date="2026-12-04",
    end_date="2026-12-04",
    start_time="10:00",
    end_time="11:00",
    all_day=False,
    location="",
    calendar_name="我的",
    color="#123456",
)


@dataclass
class FakeCalendar:
    linked: bool = True
    created: list[dict] = field(default_factory=list)


@pytest.fixture
def calendar(monkeypatch) -> FakeCalendar:
    state = FakeCalendar()

    def fetch_events(services, user_id, _start, _end):
        if not state.linked:
            raise GoogleNotAuthorizedError("還沒連結 Google", services.accounts, user_id)
        return ["10:00–11:00 牙醫"], [DENTIST]

    class Events:
        def insert(self, **kwargs):
            state.created.append(kwargs)
            return self

        @staticmethod
        def execute():
            return {"htmlLink": "https://calendar.test/event"}

    class Service:
        @staticmethod
        def events():
            return Events()

    monkeypatch.setattr("personal_agent.tools.google_calendar.fetch_events", fetch_events)
    monkeypatch.setattr("personal_agent.tools.google_calendar._writable_service", lambda *_args: Service())
    monkeypatch.setattr("personal_agent.graph.confirmation.describe_existing_event", lambda *_args: "・標題：牙醫")
    return state


async def test_menu_shortcut_returns_card_without_ai(buddy: Buddy, owner: UserContext, calendar: FakeCalendar):
    reply = await ask(buddy.assistant, owner, "今天有什麼行程？")
    assert reply.text == ""
    assert reply.schedule[0]["events"][0]["title"] == "牙醫"
    assert buddy.model.seen == []
    last = buddy.thread(OWNER_ID)["messages"][-1]
    assert last.type == "ai" and "牙醫" in last.text


async def test_menu_shortcut_falls_back_to_ai_when_not_linked(buddy: Buddy, owner: UserContext, calendar: FakeCalendar):
    calendar.linked = False
    buddy.model.say(AIMessage(content="請先連結 Google"))
    reply = await ask(buddy.assistant, owner, "今天有什麼行程？")
    assert reply.text == "請先連結 Google"
    assert not reply.schedule


async def test_listing_events_produces_card(buddy: Buddy, owner: UserContext, calendar: FakeCalendar):
    buddy.model.say(
        AIMessage(content="", tool_calls=[{"name": "list_calendar_events", "args": {"start_date": "2026-12-04", "end_date": "2026-12-04"}, "id": "l1"}]),
        AIMessage(content="今天只有牙醫"),
    )
    reply = await ask(buddy.assistant, owner, "我今天忙嗎")
    assert reply.text == "今天只有牙醫"
    assert len(reply.schedule) == 1
    humans = [message for message in buddy.thread(OWNER_ID)["messages"] if message.type == "human"]
    assert len(humans) == 1
    assert humans[0].text.startswith("[現在時間") and humans[0].text.endswith("我今天忙嗎")


async def test_write_action_waits_for_approval(buddy: Buddy, owner: UserContext, calendar: FakeCalendar):
    buddy.model.say(AIMessage(content="", tool_calls=[{"name": "create_calendar_event", "args": {"title": "客戶會議", "start": "2026-12-05 15:00"}, "id": "c1"}]))
    reply = await ask(buddy.assistant, owner, "明天下午三點跟客戶開會")
    assert reply.awaiting_confirmation and "客戶會議" in reply.text
    assert await has_pending_action(buddy.assistant, OWNER_ID)
    assert calendar.created == []
    assert buddy.thread(OWNER_ID).get("answer") == ""

    buddy.model.say(AIMessage(content="已新增客戶會議"))
    reply = await ask(buddy.assistant, owner, "好")
    assert reply.text == "已新增客戶會議"
    assert len(calendar.created) == 1
    assert not await has_pending_action(buddy.assistant, OWNER_ID)


async def test_rejection_skips_tool_and_tells_agent(buddy: Buddy, owner: UserContext, calendar: FakeCalendar):
    buddy.model.say(AIMessage(content="", tool_calls=[{"name": "delete_calendar_event", "args": {"event_id": "e1"}, "id": "d1"}]))
    reply = await ask(buddy.assistant, owner, "刪掉牙醫")
    assert reply.awaiting_confirmation and "刪除" in reply.text

    buddy.model.say(AIMessage(content="好，已取消"))
    reply = await ask(buddy.assistant, owner, "不要")
    assert reply.text == "好，已取消"
    rejected = [message for message in buddy.thread(OWNER_ID)["messages"] if message.type == "tool" and message.tool_call_id == "d1"]
    assert rejected and "沒有同意" in rejected[0].content


async def test_guest_cannot_use_owner_only_tools(buddy: Buddy):
    guest = buddy.user(FRIEND_ID, is_owner=False)
    buddy.model.say(
        AIMessage(content="", tool_calls=[{"name": "search_knowledge", "args": {"query": "x"}, "id": "k1"}]),
        AIMessage(content="沒辦法"),
    )
    await ask(buddy.assistant, guest, "查知識庫")
    tool_messages = [message for message in buddy.thread(FRIEND_ID)["messages"] if message.type == "tool"]
    assert tool_messages and "主人" in tool_messages[0].content


async def test_long_history_is_summarized(buddy: Buddy, owner: UserContext):
    history = []
    for index in range(SUMMARY_TRIGGER_MESSAGES // 2 + 1):
        history += [HumanMessage(content=f"q{index}"), AIMessage(content=f"a{index}")]
    await buddy.assistant.chat.aupdate_state({"configurable": {"thread_id": f"line-{OWNER_ID}"}}, {"messages": history}, as_node="agent")
    buddy.model.say(AIMessage(content="摘要：聊了很多"), AIMessage(content="繼續聊"))
    reply = await ask(buddy.assistant, owner, "再一題")
    state = buddy.thread(OWNER_ID)
    assert reply.text == "繼續聊"
    assert state["summary"] == "摘要：聊了很多"
    assert len(state["messages"]) <= 25


async def test_daily_briefing_is_recorded_in_chat(buddy: Buddy, owner: UserContext, calendar: FakeCalendar, monkeypatch):
    monkeypatch.setattr("personal_agent.graph.briefing.fetch_events", lambda *_args: (["10:00 牙醫"], [DENTIST]))
    monkeypatch.setattr("personal_agent.graph.briefing.load_user_places", lambda *_args: UserPlaces(home=None, work=None))
    buddy.model.say(AIMessage(content="早安！今天有牙醫"))
    reply = await daily_briefing(buddy.assistant, owner)
    assert reply.text == "早安！今天有牙醫"
    assert reply.schedule
    assert buddy.thread(OWNER_ID)["messages"][-1].content == reply.text


async def test_empty_input_ends_without_calling_ai(buddy: Buddy, owner: UserContext):
    await buddy.assistant.chat.ainvoke(
        TurnInput(), config={"configurable": {"thread_id": f"line-{OWNER_ID}"}}, context=TurnContext(user_id=OWNER_ID, is_owner=True)
    )
    assert buddy.model.seen == []


async def test_reset_clears_conversation(buddy: Buddy, owner: UserContext):
    buddy.model.say(AIMessage(content="嗨"))
    await ask(buddy.assistant, owner, "嗨")
    await reset_conversation(buddy.assistant, OWNER_ID)
    assert not buddy.thread(OWNER_ID)


async def test_expired_google_returns_real_link(buddy: Buddy, owner: UserContext):
    reply = buddy.tool("search_emails", owner.user_id)(query="is:unread")
    assert "https://buddy.test/connect/" in reply
    assert "原封不動" in reply


async def test_cancelled_turn_rolls_back_to_start(buddy: Buddy, owner: UserContext):
    buddy.model.say(AIMessage(content="第一輪回覆"))
    await ask(buddy.assistant, owner, "第一輪")
    start = await begin_turn(buddy.assistant, OWNER_ID)
    buddy.model.set_delay(1.0)
    task = asyncio.create_task(ask(buddy.assistant, owner, "查一下", start=start))
    await asyncio.sleep(0.3)
    task.cancel()
    await asyncio.wait({task})
    buddy.model.set_delay(0.0)
    buddy.model.say(AIMessage(content="合併後的回覆"))
    reply = await ask(buddy.assistant, owner, "查一下\n台北天氣", start=start)
    texts = [message.text.split("\n", 1)[-1] for message in buddy.thread(OWNER_ID)["messages"]]
    assert reply.text == "合併後的回覆"
    assert texts == ["第一輪", "第一輪回覆", "查一下\n台北天氣", "合併後的回覆"]
