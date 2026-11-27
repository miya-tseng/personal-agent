from collections.abc import Callable
from datetime import date, datetime, timezone
from typing import Any

from google.cloud import firestore

from personal_agent.storage.base import Connection, Expense, LinkState, Note, Storage

USERS = "users"
NOTES = "notes"
EXPENSES = "expenses"
CONNECTIONS = "connections"
LINK_STATES = "link_states"
NOTE_COUNTER = "next_note_number"
EXPENSE_COUNTER = "next_expense_number"


def _document_data(snapshot: firestore.DocumentSnapshot) -> dict[str, Any]:
    return snapshot.to_dict() or {}


def _user(client: firestore.Client, user_id: str) -> firestore.DocumentReference:
    return client.collection(USERS).document(user_id)


def _allocate_number(client: firestore.Client, user_id: str, counter_field: str) -> int:
    user_ref = _user(client, user_id)

    @firestore.transactional
    def increment(transaction: firestore.Transaction) -> int:
        snapshot = user_ref.get(transaction=transaction)
        number = ((_document_data(snapshot)).get(counter_field, 0) if snapshot.exists else 0) + 1
        transaction.set(user_ref, {counter_field: number}, merge=True)
        return number

    return increment(client.transaction())


class FirestoreNoteRepository:
    def __init__(self, client: firestore.Client):
        self._client = client

    def _collection(self, user_id: str):
        return _user(self._client, user_id).collection(NOTES)

    def add(self, user_id: str, kind: str, content: str, due_date: str | None, created_at: str) -> int:
        number = _allocate_number(self._client, user_id, NOTE_COUNTER)
        self._collection(user_id).document(str(number)).set(
            {"kind": kind, "content": content, "due_date": due_date, "created_at": created_at, "done": False}
        )
        return number

    def list(self, user_id: str) -> list[Note]:
        return [
            Note(int(doc.id), data["kind"], data["content"], data.get("due_date"), data["created_at"], data.get("done", False))
            for doc in self._collection(user_id).stream()
            for data in [_document_data(doc)]
        ]

    def set_done(self, user_id: str, number: int) -> bool:
        reference = self._collection(user_id).document(str(number))
        if not reference.get().exists:
            return False
        reference.update({"done": True})
        return True

    def delete(self, user_id: str, number: int) -> bool:
        reference = self._collection(user_id).document(str(number))
        if not reference.get().exists:
            return False
        reference.delete()
        return True


class FirestoreExpenseRepository:
    def __init__(self, client: firestore.Client):
        self._client = client

    def _collection(self, user_id: str):
        return _user(self._client, user_id).collection(EXPENSES)

    def add(self, user_id: str, spent_on: date, amount: float, category: str, note: str, created_at: str) -> int:
        number = _allocate_number(self._client, user_id, EXPENSE_COUNTER)
        self._collection(user_id).document(str(number)).set(
            {"spent_on": spent_on.isoformat(), "amount": amount, "category": category, "note": note, "created_at": created_at}
        )
        return number

    def list(self, user_id: str, first_day: date, last_day: date) -> list[Expense]:
        query = (
            self._collection(user_id)
            .where(filter=firestore.FieldFilter("spent_on", ">=", first_day.isoformat()))
            .where(filter=firestore.FieldFilter("spent_on", "<=", last_day.isoformat()))
        )
        return [
            Expense(int(doc.id), data["spent_on"], data["amount"], data["category"], data.get("note", ""), data["created_at"])
            for doc in query.stream()
            for data in [_document_data(doc)]
        ]

    def delete(self, user_id: str, number: int) -> bool:
        reference = self._collection(user_id).document(str(number))
        if not reference.get().exists:
            return False
        reference.delete()
        return True


class FirestoreConnectionRepository:
    def __init__(self, client: firestore.Client):
        self._client = client

    def _collection(self, user_id: str):
        return _user(self._client, user_id).collection(CONNECTIONS)

    @staticmethod
    def _from_document(connector_id: str, data: dict) -> Connection:
        return Connection(connector_id, data["token_ciphertext"], data.get("account_label", ""), data.get("scopes", []), data.get("linked_at", ""))

    def get(self, user_id: str, connector_id: str) -> Connection | None:
        snapshot = self._collection(user_id).document(connector_id).get()
        return self._from_document(connector_id, _document_data(snapshot)) if snapshot.exists else None

    def save(self, user_id: str, connection: Connection) -> None:
        self._collection(user_id).document(connection.connector_id).set(
            {
                "token_ciphertext": connection.token_ciphertext,
                "account_label": connection.account_label,
                "scopes": connection.scopes,
                "linked_at": connection.linked_at,
            }
        )

    def delete(self, user_id: str, connector_id: str) -> bool:
        reference = self._collection(user_id).document(connector_id)
        if not reference.get().exists:
            return False
        reference.delete()
        return True

    def list(self, user_id: str) -> list[Connection]:
        return [self._from_document(doc.id, _document_data(doc)) for doc in self._collection(user_id).stream()]


class FirestoreLinkStateRepository:
    def __init__(self, client: firestore.Client):
        self._client = client

    @staticmethod
    def _from_document(state: str, data: dict) -> LinkState:
        return LinkState(state, data["user_id"], data["connector_id"], data["code_verifier"], data["expires_at"])

    def create(self, link_state: LinkState) -> None:
        self._client.collection(LINK_STATES).document(link_state.state).set(
            {
                "user_id": link_state.user_id,
                "connector_id": link_state.connector_id,
                "code_verifier": link_state.code_verifier,
                "expires_at": link_state.expires_at,
            }
        )

    def peek(self, state: str) -> LinkState | None:
        snapshot = self._client.collection(LINK_STATES).document(state).get()
        if not snapshot.exists:
            return None
        link_state = self._from_document(state, _document_data(snapshot))
        return link_state if link_state.expires_at > datetime.now(timezone.utc) else None

    def consume(self, state: str) -> LinkState | None:
        reference = self._client.collection(LINK_STATES).document(state)

        @firestore.transactional
        def take(transaction: firestore.Transaction) -> LinkState | None:
            snapshot = reference.get(transaction=transaction)
            if not snapshot.exists:
                return None
            transaction.delete(reference)
            return self._from_document(state, _document_data(snapshot))

        link_state = take(self._client.transaction())
        if link_state is None or link_state.expires_at <= datetime.now(timezone.utc):
            return None
        return link_state


class FirestoreUserPreferenceRepository:
    def __init__(self, client: firestore.Client):
        self._client = client

    def get(self, user_id: str) -> dict:
        snapshot = _user(self._client, user_id).get()
        return dict((_document_data(snapshot)).get("preferences", {})) if snapshot.exists else {}

    def update(self, user_id: str, values: dict) -> None:
        _user(self._client, user_id).set({"preferences": values}, merge=True)


def build_firestore_storage(project_id: str, database: str) -> Storage:
    client_factory: Callable[..., firestore.Client] = firestore.Client
    client = client_factory(project=project_id, database=database)
    return Storage(
        notes=FirestoreNoteRepository(client),
        expenses=FirestoreExpenseRepository(client),
        connections=FirestoreConnectionRepository(client),
        link_states=FirestoreLinkStateRepository(client),
        preferences=FirestoreUserPreferenceRepository(client),
    )
