import argparse
import json
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path

from google.oauth2.credentials import Credentials

from personal_agent.config import load_settings
from personal_agent.connectors.google import GoogleConnector
from personal_agent.services import build_services


def _table_exists(connection: sqlite3.Connection, table: str) -> bool:
    return connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def migrate_sqlite(services, owner_id: str, sqlite_path: Path) -> tuple[int, int]:
    with closing(sqlite3.connect(sqlite_path)) as connection:
        notes = (
            connection.execute("SELECT kind, content, due_date, created_at, done FROM notes ORDER BY id").fetchall()
            if _table_exists(connection, "notes")
            else []
        )
        expenses = (
            connection.execute("SELECT spent_on, amount, category, note, created_at FROM expenses ORDER BY id").fetchall()
            if _table_exists(connection, "expenses")
            else []
        )
    for kind, content, due_date, created_at, done in notes:
        number = services.storage.notes.add(owner_id, kind, content, due_date, created_at)
        if done:
            services.storage.notes.set_done(owner_id, number)
    for spent_on, amount, category, note, created_at in expenses:
        services.storage.expenses.add(owner_id, date.fromisoformat(spent_on), amount, category, note, created_at)
    return len(notes), len(expenses)


def migrate_google_token(services, owner_id: str, token_path: Path) -> str:
    token_json = token_path.read_text(encoding="utf-8")
    scopes = json.loads(token_json).get("scopes", [])
    credentials = Credentials.from_authorized_user_info(json.loads(token_json))
    label = GoogleConnector._account_label(credentials, scopes)
    services.accounts.import_token(owner_id, "google", token_json, label, scopes)
    return label


def main() -> None:
    parser = argparse.ArgumentParser(description="把舊的 SQLite 資料與 Google 授權搬到 Firestore（歸到主人帳號下）")
    parser.add_argument("--sqlite", type=Path, help="舊的 conversations.sqlite 路徑")
    parser.add_argument("--google-token", type=Path, help="舊的 google_token.json 路徑")
    arguments = parser.parse_args()
    settings = load_settings()
    if not settings.owner_user_id:
        raise SystemExit("請先設定 OWNER_USER_ID")
    services = build_services(settings)
    if arguments.sqlite:
        note_count, expense_count = migrate_sqlite(services, settings.owner_user_id, arguments.sqlite)
        print(f"已搬移 {note_count} 筆備忘、{expense_count} 筆記帳")
    if arguments.google_token:
        print(f"已匯入 Google 授權：{migrate_google_token(services, settings.owner_user_id, arguments.google_token)}")


if __name__ == "__main__":
    main()
