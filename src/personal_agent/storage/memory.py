import threading
from collections import defaultdict
from dataclasses import replace
from datetime import date, datetime, timezone

from personal_agent.storage.base import Connection, Expense, LinkState, Note, Storage


class InMemoryNoteRepository:
    def __init__(self):
        self._notes: dict[str, dict[int, Note]] = defaultdict(dict)
        self._lock = threading.Lock()

    def add(self, user_id: str, kind: str, content: str, due_date: str | None, created_at: str) -> int:
        with self._lock:
            number = max(self._notes[user_id], default=0) + 1
            self._notes[user_id][number] = Note(number, kind, content, due_date, created_at)
            return number

    def list(self, user_id: str) -> list[Note]:
        return list(self._notes[user_id].values())

    def set_done(self, user_id: str, number: int) -> bool:
        note = self._notes[user_id].get(number)
        if note is None:
            return False
        self._notes[user_id][number] = replace(note, done=True)
        return True

    def delete(self, user_id: str, number: int) -> bool:
        return self._notes[user_id].pop(number, None) is not None


class InMemoryExpenseRepository:
    def __init__(self):
        self._expenses: dict[str, dict[int, Expense]] = defaultdict(dict)
        self._lock = threading.Lock()

    def add(self, user_id: str, spent_on: date, amount: float, category: str, note: str, created_at: str) -> int:
        with self._lock:
            number = max(self._expenses[user_id], default=0) + 1
            self._expenses[user_id][number] = Expense(number, spent_on.isoformat(), amount, category, note, created_at)
            return number

    def list(self, user_id: str, first_day: date, last_day: date) -> list[Expense]:
        return [
            expense
            for expense in self._expenses[user_id].values()
            if first_day.isoformat() <= expense.spent_on <= last_day.isoformat()
        ]

    def delete(self, user_id: str, number: int) -> bool:
        return self._expenses[user_id].pop(number, None) is not None


class InMemoryConnectionRepository:
    def __init__(self):
        self._connections: dict[str, dict[str, Connection]] = defaultdict(dict)

    def get(self, user_id: str, connector_id: str) -> Connection | None:
        return self._connections[user_id].get(connector_id)

    def save(self, user_id: str, connection: Connection) -> None:
        self._connections[user_id][connection.connector_id] = connection

    def delete(self, user_id: str, connector_id: str) -> bool:
        return self._connections[user_id].pop(connector_id, None) is not None

    def list(self, user_id: str) -> list[Connection]:
        return list(self._connections[user_id].values())


class InMemoryLinkStateRepository:
    def __init__(self):
        self._states: dict[str, LinkState] = {}
        self._lock = threading.Lock()

    def create(self, link_state: LinkState) -> None:
        self._states[link_state.state] = link_state

    def peek(self, state: str) -> LinkState | None:
        link_state = self._states.get(state)
        if link_state is None or link_state.expires_at <= datetime.now(timezone.utc):
            return None
        return link_state

    def consume(self, state: str) -> LinkState | None:
        with self._lock:
            link_state = self._states.pop(state, None)
        if link_state is None or link_state.expires_at <= datetime.now(timezone.utc):
            return None
        return link_state


class InMemoryUserPreferenceRepository:
    def __init__(self):
        self._preferences: dict[str, dict] = defaultdict(dict)

    def get(self, user_id: str) -> dict:
        return dict(self._preferences[user_id])

    def update(self, user_id: str, values: dict) -> None:
        self._preferences[user_id].update(values)


def build_in_memory_storage() -> Storage:
    return Storage(
        notes=InMemoryNoteRepository(),
        expenses=InMemoryExpenseRepository(),
        connections=InMemoryConnectionRepository(),
        link_states=InMemoryLinkStateRepository(),
        preferences=InMemoryUserPreferenceRepository(),
    )
