from typing import Annotated

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages
from pydantic import BaseModel, Field

from personal_agent.context import UserContext


class TurnContext(UserContext):
    text: str = ""
    image: bytes | None = None
    image_mime_type: str = "image/jpeg"


class ChatState(BaseModel):
    messages: Annotated[list[AnyMessage], add_messages] = Field(default_factory=list)
    summary: str = ""
    schedule: list[dict] = Field(default_factory=list)
    answer: str = ""


class TurnInput(BaseModel):
    schedule: list[dict] = Field(default_factory=list)
    answer: str = ""


class BriefingInput(BaseModel):
    briefing: str = ""


class BriefingState(BaseModel):
    calendar: str = ""
    schedule: dict | None = None
    todos: str = ""
    weather: str = ""
    briefing: str = ""
