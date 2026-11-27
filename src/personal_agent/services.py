from dataclasses import dataclass

from personal_agent.accounts.service import AccountService
from personal_agent.config import Settings
from personal_agent.accounts.connectors import build_connectors
from personal_agent.accounts.crypto import TokenCipher
from personal_agent.storage import Storage, build_storage


@dataclass(frozen=True)
class Services:
    settings: Settings
    storage: Storage
    accounts: AccountService


def build_services(settings: Settings, storage: Storage | None = None) -> Services:
    if not settings.token_encryption_key:
        raise SystemExit("請設定 TOKEN_ENCRYPTION_KEY（可用 `uv run python -m personal_agent.accounts.crypto` 產生）")
    storage = storage or build_storage(settings)
    accounts = AccountService(
        storage=storage,
        cipher=TokenCipher(settings.token_encryption_key),
        connectors=build_connectors(settings),
        public_base_url=settings.public_base_url,
    )
    return Services(settings=settings, storage=storage, accounts=accounts)
