from datetime import date

import pytest
from langchain_core.messages import AIMessage

import personal_agent.tools.google_calendar as google_calendar
from personal_agent.context import UserContext
from personal_agent.graph import after_account_linked, ask, welcome
from personal_agent.graph.onboarding import ONBOARDING_PREFERENCE, parse_work_schedule
from personal_agent.graph.shortcuts import schedule_shortcut_range
from personal_agent.storage.base import Connection
from personal_agent.tools.accounts import daily_briefing_enabled
from personal_agent.tools.places import Place, load_user_places
from tests.conftest import Buddy
from tests.environment import FRIEND_ID, OWNER_ID

PLACES = {
    "中和": Place("新北市中和區", 24.99, 121.48, "TW", "新北市", "中和區"),
    "我在信義區上班": Place("臺北市信義區", 25.03, 121.56, "TW", "臺北市", "信義區"),
    "板橋": Place("新北市板橋區", 25.01, 121.46, "TW", "新北市", "板橋區"),
}
DENTIST = google_calendar.ScheduleEntry("e1", "牙醫", "2026-12-04", "2026-12-04", "10:00", "11:00", False, "", "我的", "#123456")


@pytest.fixture(autouse=True)
def fake_world(monkeypatch) -> None:
    def resolve(_settings, text):
        return PLACES.get(text.strip())

    monkeypatch.setattr("personal_agent.tools.places.resolve_place", resolve)
    monkeypatch.setattr("personal_agent.graph.onboarding.resolve_place", resolve)
    monkeypatch.setattr("personal_agent.tools.google_calendar.fetch_events", lambda *_args: (["10:00 牙醫"], [DENTIST]))


def connect_google(buddy: Buddy, user_id: str) -> None:
    buddy.services.storage.connections.save(user_id, Connection("google", "cipher", "me@gmail.test", [], "now"))


async def test_full_onboarding_conversation(buddy: Buddy):
    friend = UserContext(user_id=FRIEND_ID, is_owner=False)
    reply = await welcome(buddy.assistant, friend)
    assert "我是 Buddy" in reply.text and "①" in reply.text and "https://buddy.test/connect/" in reply.text
    assert reply.suggestions == ["已經連好了", "之後再說"]

    reply = await ask(buddy.assistant, friend, "之後再說")
    assert "②" in reply.text and "天氣" in reply.text and reply.suggestions == ["跳過"]

    reply = await ask(buddy.assistant, friend, "火星基地")
    assert "找不到" in reply.text and buddy.assistant.onboarding.current_step(FRIEND_ID) == "home"

    reply = await ask(buddy.assistant, friend, "今天有什麼行程？")
    assert reply.schedule and buddy.assistant.onboarding.current_step(FRIEND_ID) == "home"

    reply = await ask(buddy.assistant, friend, "中和")
    assert "新北市中和區" in reply.text and "③" in reply.text

    reply = await ask(buddy.assistant, friend, "我在信義區上班")
    assert "臺北市信義區" in reply.text and "④" in reply.text and "週一到週五" in reply.suggestions

    reply = await ask(buddy.assistant, friend, "週一到週五，週三在家")
    saved = load_user_places(buddy.services, FRIEND_ID)
    assert saved.work_days == (1, 2, 3, 4, 5) and saved.remote_days == (3,)
    assert "週一、週二、週四、週五去公司" in reply.text and "⑤" in reply.text

    reply = await ask(buddy.assistant, friend, "好")
    assert "設定完成" in reply.text and "新北市中和區" in reply.text
    assert daily_briefing_enabled(buddy.services, FRIEND_ID)
    assert not buddy.assistant.onboarding.is_active(FRIEND_ID)

    buddy.model.say(AIMessage(content="嗨嗨"))
    reply = await ask(buddy.assistant, friend, "嗨")
    assert reply.text == "嗨嗨" and not reply.suggestions


async def test_restart_asks_again_and_can_stop(buddy: Buddy):
    friend = buddy.user(FRIEND_ID, is_owner=False)
    connect_google(buddy, FRIEND_ID)
    reply = await ask(buddy.assistant, friend, "重新設定")
    assert "重新設定" in reply.text and "②" in reply.text
    await ask(buddy.assistant, friend, "板橋")
    home = load_user_places(buddy.services, FRIEND_ID).home
    assert home is not None and home.district == "板橋區"
    reply = await ask(buddy.assistant, friend, "先不要設定")
    assert "先不設定" in reply.text and not buddy.assistant.onboarding.is_active(FRIEND_ID)


async def test_first_message_from_new_user_starts_onboarding(buddy: Buddy):
    reply = await ask(buddy.assistant, UserContext(user_id=FRIEND_ID, is_owner=False), "你好")
    assert "我是 Buddy" in reply.text and buddy.assistant.onboarding.is_active(FRIEND_ID)


async def test_existing_conversation_is_not_interrupted(buddy: Buddy):
    owner = buddy.user(OWNER_ID)
    buddy.model.say(AIMessage(content="第一句"), AIMessage(content="第二句"))
    await ask(buddy.assistant, owner, "一")
    buddy.services.storage.preferences.update(OWNER_ID, {ONBOARDING_PREFERENCE: None})
    reply = await ask(buddy.assistant, owner, "二")
    assert reply.text == "第二句"


async def test_linking_google_pushes_next_question(buddy: Buddy):
    friend = UserContext(user_id=FRIEND_ID, is_owner=False)
    await welcome(buddy.assistant, friend)
    connect_google(buddy, FRIEND_ID)
    reply = await after_account_linked(buddy.assistant, friend)
    assert reply is not None and "Google 已經連好了" in reply.text and "②" in reply.text


async def test_no_follow_up_outside_onboarding(buddy: Buddy):
    owner = buddy.user(OWNER_ID)
    assert await after_account_linked(buddy.assistant, owner) is None


async def test_connected_user_skips_google_step(buddy: Buddy):
    connect_google(buddy, FRIEND_ID)
    reply = await welcome(buddy.assistant, UserContext(user_id=FRIEND_ID, is_owner=False))
    assert "①" not in reply.text and "②" in reply.text


@pytest.mark.parametrize(
    ("text", "work_days", "remote_days"),
    [
        ("週一到週五，週三在家", [1, 2, 3, 4, 5], [3]),
        ("週一到週四", [1, 2, 3, 4], []),
        ("一三五", [1, 3, 5], []),
        ("週五到週一", [1, 5, 6, 7], []),
        ("每天", [1, 2, 3, 4, 5, 6, 7], []),
        ("週一到週五 週三週五在家", [1, 2, 3, 4, 5], [3, 5]),
        ("星期一到星期六，禮拜天休息", [1, 2, 3, 4, 5, 6], []),
        ("每天，週末休息", [1, 2, 3, 4, 5], []),
        ("平日，週三在家", [1, 2, 3, 4, 5], [3]),
        ("隨便", [], []),
    ],
)
def test_parse_work_schedule(text, work_days, remote_days):
    assert parse_work_schedule(text) == (work_days, remote_days)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("今天有什麼行程？", (date(2026, 12, 9), date(2026, 12, 9))),
        ("這週有什麼行程？", (date(2026, 12, 9), date(2026, 12, 13))),
        ("2026-12-25 有什麼行程？", (date(2026, 12, 25), date(2026, 12, 25))),
        ("今天天氣如何", None),
    ],
)
def test_schedule_shortcuts(text, expected):
    assert schedule_shortcut_range(text, date(2026, 12, 9)) == expected
