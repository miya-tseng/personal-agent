from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Protocol


@dataclass(frozen=True)
class Note:
    number: int
    kind: str
    content: str
    due_date: str | None
    created_at: str
    done: bool = False


@dataclass(frozen=True)
class Expense:
    number: int
    spent_on: str
    amount: float
    category: str
    note: str
    created_at: str


@dataclass(frozen=True)
class Connection:
    connector_id: str
    token_ciphertext: str
    account_label: str
    scopes: list[str] = field(default_factory=list)
    linked_at: str = ""


@dataclass(frozen=True)
class LinkState:
    state: str
    user_id: str
    connector_id: str
    code_verifier: str
    expires_at: datetime


class NoteRepository(Protocol):
    def add(self, user_id: str, kind: str, content: str, due_date: str | None, created_at: str) -> int: ...
    def list(self, user_id: str) -> list[Note]: ...
    def set_done(self, user_id: str, number: int) -> bool: ...
    def delete(self, user_id: str, number: int) -> bool: ...


class ExpenseRepository(Protocol):
    def add(self, user_id: str, spent_on: date, amount: float, category: str, note: str, created_at: str) -> int: ...
    def list(self, user_id: str, first_day: date, last_day: date) -> list[Expense]: ...
    def delete(self, user_id: str, number: int) -> bool: ...


class ConnectionRepository(Protocol):
    def get(self, user_id: str, connector_id: str) -> Connection | None: ...
    def save(self, user_id: str, connection: Connection) -> None: ...
    def delete(self, user_id: str, connector_id: str) -> bool: ...
    def list(self, user_id: str) -> list[Connection]: ...


class LinkStateRepository(Protocol):
    def create(self, link_state: LinkState) -> None: ...
    def peek(self, state: str) -> LinkState | None: ...
    def consume(self, state: str) -> LinkState | None: ...


class UserPreferenceRepository(Protocol):
    def get(self, user_id: str) -> dict: ...
    def update(self, user_id: str, values: dict) -> None: ...


@dataclass(frozen=True)
class Storage:
    notes: NoteRepository
    expenses: ExpenseRepository
    connections: ConnectionRepository
    link_states: LinkStateRepository
    preferences: UserPreferenceRepository
