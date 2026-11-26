import logging
import secrets
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from personal_agent.connectors.base import Connector
from personal_agent.crypto import TokenCipher
from personal_agent.storage.base import Connection, LinkState, Storage

logger = logging.getLogger(__name__)

LINK_LIFETIME = timedelta(minutes=10)
STATE_BYTES = 32
CODE_VERIFIER_BYTES = 64


class AccountLinkError(RuntimeError):
    pass


class NotConnectedError(RuntimeError):
    def __init__(self, connector_id: str):
        super().__init__(connector_id)
        self.connector_id = connector_id


class AccountService:
    def __init__(self, storage: Storage, cipher: TokenCipher, connectors: dict[str, Connector], public_base_url: str):
        self._storage = storage
        self._cipher = cipher
        self._connectors = connectors
        self._public_base_url = public_base_url.rstrip("/")

    @property
    def connectors(self) -> dict[str, Connector]:
        return self._connectors

    def _connector(self, connector_id: str) -> Connector:
        connector = self._connectors.get(connector_id)
        if connector is None:
            raise AccountLinkError(f"不支援的服務：{connector_id}")
        if not connector.is_configured:
            raise AccountLinkError(f"{connector.display_name} 的連結功能還沒設定好。")
        return connector

    def _redirect_uri(self, connector_id: str) -> str:
        return f"{self._public_base_url}/oauth/{connector_id}/callback"

    def create_link(self, user_id: str, connector_id: str) -> str:
        self._connector(connector_id)
        if not self._public_base_url:
            raise AccountLinkError("PUBLIC_BASE_URL 尚未設定，無法產生授權連結。")
        state = secrets.token_urlsafe(STATE_BYTES)
        self._storage.link_states.create(
            LinkState(
                state=state,
                user_id=user_id,
                connector_id=connector_id,
                code_verifier=secrets.token_urlsafe(CODE_VERIFIER_BYTES),
                expires_at=datetime.now(timezone.utc) + LINK_LIFETIME,
            )
        )
        return f"{self._public_base_url}/connect/{state}"

    def authorization_redirect(self, state: str) -> str:
        link_state = self._storage.link_states.peek(state)
        if link_state is None:
            raise AccountLinkError("這個授權連結已失效，請回 LINE 再要一次連結。")
        connector = self._connector(link_state.connector_id)
        return connector.authorization_url(state, link_state.code_verifier, self._redirect_uri(link_state.connector_id))

    def complete_link(self, connector_id: str, state: str, code: str) -> tuple[str, str]:
        link_state = self._storage.link_states.consume(state)
        if link_state is None or link_state.connector_id != connector_id:
            raise AccountLinkError("這個授權連結已失效或已使用過，請回 LINE 再要一次連結。")
        connector = self._connector(connector_id)
        account = connector.exchange_code(code, link_state.code_verifier, self._redirect_uri(connector_id))
        self._storage.connections.save(
            link_state.user_id,
            Connection(
                connector_id=connector_id,
                token_ciphertext=self._cipher.encrypt(account.token_json),
                account_label=account.account_label,
                scopes=account.scopes,
                linked_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            ),
        )
        return link_state.user_id, account.account_label

    def import_token(self, user_id: str, connector_id: str, token_json: str, account_label: str, scopes: list[str]) -> None:
        self._storage.connections.save(
            user_id,
            Connection(
                connector_id=connector_id,
                token_ciphertext=self._cipher.encrypt(token_json),
                account_label=account_label,
                scopes=scopes,
                linked_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            ),
        )

    def load_token(self, user_id: str, connector_id: str) -> str:
        connection = self._storage.connections.get(user_id, connector_id)
        if connection is None:
            raise NotConnectedError(connector_id)
        return self._cipher.decrypt(connection.token_ciphertext)

    def update_token(self, user_id: str, connector_id: str, token_json: str) -> None:
        connection = self._storage.connections.get(user_id, connector_id)
        if connection is None:
            return
        self._storage.connections.save(user_id, replace(connection, token_ciphertext=self._cipher.encrypt(token_json)))

    def disconnect(self, user_id: str, connector_id: str) -> bool:
        connection = self._storage.connections.get(user_id, connector_id)
        if connection is None:
            return False
        connector = self._connectors.get(connector_id)
        if connector is not None:
            try:
                connector.revoke(self._cipher.decrypt(connection.token_ciphertext))
            except Exception:
                logger.warning("Failed to revoke %s token for a user", connector_id, exc_info=True)
        return self._storage.connections.delete(user_id, connector_id)

    def connected_accounts(self, user_id: str) -> list[Connection]:
        return self._storage.connections.list(user_id)
