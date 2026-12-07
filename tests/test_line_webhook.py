import asyncio
import base64
import hashlib
import hmac
import itertools
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from unittest.mock import AsyncMock

import httpx
import pytest
from langchain_core.messages import AIMessage

import personal_agent.line.app as line_app
from personal_agent.tools.places import UserPlaces
from personal_agent.tools.weather import PeriodWeather
from tests.conftest import Buddy
from tests.environment import FRIEND_ID, LINE_SECRET, OWNER_ID, TASK_TOKEN

STRANGER_ID = "U" + "9" * 32


@dataclass
class LineHarness:
    client: httpx.AsyncClient
    api: AsyncMock
    buddy: Buddy

    def sent(self) -> list[tuple[str, list[str]]]:
        messages = []
        for call in self.api.reply_message.call_args_list:
            request = call.args[0]
            messages.append((request.reply_token, [getattr(m, "text", None) or getattr(m, "alt_text", "") for m in request.messages]))
        for call in self.api.push_message.call_args_list:
            messages.append(("push", [getattr(m, "text", None) or getattr(m, "alt_text", "") for m in call.args[0].messages]))
        return messages

    def last_quick_reply_labels(self) -> list[str]:
        request = self.api.reply_message.call_args.args[0]
        quick_reply = request.messages[-1].quick_reply
        return [item.action.label for item in quick_reply.items] if quick_reply else []


event_ids = itertools.count()


def signed(events: list[dict]) -> tuple[str, dict]:
    body = json.dumps({"destination": "buddy", "events": events})
    signature = base64.b64encode(hmac.new(LINE_SECRET.encode(), body.encode(), hashlib.sha256).digest()).decode()
    return body, {"X-Line-Signature": signature, "Content-Type": "application/json"}


def event(user_id: str, kind: str, **fields) -> dict:
    number = next(event_ids)
    source = fields.pop("source", {"type": "user", "userId": user_id})
    return {
        "mode": "active",
        "timestamp": 1,
        "webhookEventId": f"event-{number}",
        "deliveryContext": {"isRedelivery": False},
        "source": source,
        "replyToken": f"rt-{number}",
        "type": kind,
        **fields,
    }


def text_event(user_id: str, text: str, **fields) -> dict:
    return event(user_id, "message", message={"type": "text", "id": str(next(event_ids)), "quoteToken": "q", "text": text}, **fields)


@pytest.fixture
async def line(buddy: Buddy, monkeypatch) -> AsyncIterator[LineHarness]:
    api = AsyncMock()
    monkeypatch.setattr("personal_agent.line.app.MESSAGE_GATHER_SECONDS", 0.05)
    monkeypatch.setattr("personal_agent.line.app._runtime", line_app.Runtime(
        services=buddy.services,
        checkpointer=buddy.assistant.checkpointer,
        line_api=api,
        line_blob_api=AsyncMock(),
        assistant=buddy.assistant,
    ))
    line_app.pending_turns.clear()
    buddy.user(OWNER_ID)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=line_app.app), base_url="https://line.test") as client:
        yield LineHarness(client=client, api=api, buddy=buddy)


async def post(line: LineHarness, *events: dict, after: float = 0.0) -> httpx.Response:
    await asyncio.sleep(after)
    body, headers = signed(list(events))
    return await line.client.post("/callback", content=body, headers=headers)


async def test_help_is_answered_without_ai(line: LineHarness):
    response = await post(line, text_event(OWNER_ID, "說明"))
    assert response.status_code == 200
    assert line.sent()[0][1][0].startswith("我可以幫你")
    assert line.buddy.model.seen == []


async def test_chat_message_gets_ai_reply(line: LineHarness):
    line.buddy.model.say(AIMessage(content="你好呀"))
    await post(line, text_event(OWNER_ID, "嗨"))
    assert [texts for _, texts in line.sent()] == [["你好呀"]]


async def test_month_postback_shows_calendar(line: LineHarness):
    await post(line, event(OWNER_ID, "postback", postback={"data": "calendar-month:2026-12"}))
    assert "2026 年 12 月" in line.sent()[0][1][0]


async def test_group_messages_are_ignored(line: LineHarness):
    await post(line, text_event(OWNER_ID, "嗨", source={"type": "group", "groupId": "g", "userId": OWNER_ID}))
    assert line.sent() == []


async def test_invalid_signature_is_rejected(line: LineHarness):
    response = await line.client.post("/callback", content="{}", headers={"X-Line-Signature": "bad"})
    assert response.status_code == 400


async def test_stranger_gets_their_user_id(line: LineHarness):
    await post(line, text_event(STRANGER_ID, "嗨"))
    assert STRANGER_ID in line.sent()[0][1][0]


async def test_follow_starts_onboarding_with_buttons(line: LineHarness):
    await post(line, event(FRIEND_ID, "follow", follow={"isUnblocked": False}))
    assert "我是 Buddy" in line.sent()[0][1][0]
    assert line.last_quick_reply_labels() == ["已經連好了", "之後再說"]


async def test_daily_briefing_endpoint(line: LineHarness, monkeypatch):
    monkeypatch.setattr("personal_agent.graph.briefing.period_weather", lambda *_args: PeriodWeather("晴", 10, 20, 25, "test"))
    monkeypatch.setattr("personal_agent.graph.briefing.load_user_places", lambda *_args: UserPlaces(home=None, work=None))
    line.buddy.model.say(AIMessage(content="早安！"))
    response = await line.client.post("/tasks/daily-briefing", headers={"X-Task-Token": TASK_TOKEN})
    assert response.json() == {"sent": 1, "failed": 0}
    assert ("push", ["早安！"]) in line.sent()
    forbidden = await line.client.post("/tasks/daily-briefing", headers={"X-Task-Token": "wrong"})
    assert forbidden.status_code == 403


async def test_public_pages_for_oauth_consent(line: LineHarness):
    for path in ("/", "/privacy", "/terms"):
        response = await line.client.get(path)
        assert response.status_code == 200 and "Buddy" in response.text


async def test_quick_messages_are_answered_once(line: LineHarness, monkeypatch):
    monkeypatch.setattr("personal_agent.line.app.MESSAGE_GATHER_SECONDS", 0.4)
    line.buddy.model.say(AIMessage(content="好，明天下午三點"))
    await asyncio.gather(post(line, text_event(OWNER_ID, "明天下午")), post(line, text_event(OWNER_ID, "三點開會"), after=0.15))
    sent = line.sent()
    assert len(sent) == 1 and sent[0][1] == ["好，明天下午三點"]
    assert line.buddy.model.seen == ["明天下午\n三點開會"]


async def test_message_during_processing_restarts_with_merged_text(line: LineHarness, monkeypatch):
    monkeypatch.setattr("personal_agent.line.app.MESSAGE_GATHER_SECONDS", 0.2)
    line.buddy.model.set_delay(0.8)
    line.buddy.model.say(AIMessage(content="台北今天晴"))

    async def second_message():
        await asyncio.sleep(0.5)
        line.buddy.model.set_delay(0.0)
        return await post(line, text_event(OWNER_ID, "台北天氣"))

    await asyncio.gather(post(line, text_event(OWNER_ID, "查一下")), second_message())
    assert [texts for _, texts in line.sent()] == [["台北今天晴"]]
    assert line.buddy.model.seen == ["查一下", "查一下\n台北天氣"]
    humans = [m.text for m in line.buddy.thread(OWNER_ID)["messages"] if m.type == "human"]
    assert len(humans) == 1 and humans[0].endswith("查一下\n台北天氣")
