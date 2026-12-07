from typing import Annotated

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages
from pydantic import BaseModel, Field

from personal_agent.context import UserContext


class TurnContext(UserContext):
    image: bytes | None = None
    image_mime_type: str = "image/jpeg"


class ChatState(BaseModel):
    messages: Annotated[list[AnyMessage], add_messages] = Field(default_factory=list)
    summary: str = ""
    schedule: list[dict] = Field(default_factory=list)
    answer: str = ""
    suggestions: list[str] = Field(default_factory=list)


class TurnInput(BaseModel):
    messages: Annotated[list[AnyMessage], add_messages] = Field(default_factory=list)
    schedule: list[dict] = Field(default_factory=list)
    answer: str = ""


class BriefingInput(BaseModel):
    briefing: str = ""


class BriefingState(BaseModel):
    calendar: str = ""
    schedule: dict | None = None
    todos: str = ""
    places: dict | None = None
    weather: str = ""
    briefing: str = ""
