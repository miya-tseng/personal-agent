import json

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

from personal_agent.accounts.service import AccountLinkError, AccountService, NotConnectedError
from personal_agent.accounts.connectors.google import (
    CALENDAR_READ_SCOPE,
    CALENDAR_WRITE_EVENTS_SCOPE,
    GMAIL_COMPOSE_SCOPE,
    GMAIL_READ_SCOPE,
)

__all__ = [
    "CALENDAR_READ_SCOPE",
    "CALENDAR_WRITE_EVENTS_SCOPE",
    "GMAIL_COMPOSE_SCOPE",
    "GMAIL_READ_SCOPE",
    "GoogleNotAuthorizedError",
    "google_service",
]

CONNECTOR_ID = "google"
NOT_CONNECTED_REASON = "使用者還沒連結 Google 帳號。"
MISSING_SCOPE_REASON = "使用者連結 Google 時沒有勾選這項權限，需要重新授權並勾選全部權限。"
EXPIRED_REASON = "使用者的 Google 授權已失效（Google app 還在測試階段，授權每 7 天會過期），需要重新授權。"
LINK_INSTRUCTIONS = (
    "{reason}\n把下面這個授權連結原封不動傳給使用者，說明「點開 → 登入 Google → 按允許，完成後我會通知你」。"
    "連結只能用這一個，絕對不要自己產生、修改或猜測任何授權網址：\n{link}"
)
LINK_UNAVAILABLE = "{reason}\n目前無法產生授權連結，請使用者稍後說「連結 Google」再試一次。不要自己產生任何授權網址。"


class GoogleNotAuthorizedError(RuntimeError):
    def __init__(self, reason: str, accounts: AccountService, user_id: str):
        super().__init__(reason)
        self.reason = reason
        self._accounts = accounts
        self._user_id = user_id

    def instructions_with_link(self) -> str:
        try:
            link = self._accounts.create_link(self._user_id, CONNECTOR_ID)
        except AccountLinkError:
            return LINK_UNAVAILABLE.format(reason=self.reason)
        return LINK_INSTRUCTIONS.format(reason=self.reason, link=link)


def google_service(accounts: AccountService, user_id: str, api: str, version: str, required_scopes: list[str]):
    try:
        token_json = accounts.load_token(user_id, CONNECTOR_ID)
    except NotConnectedError:
        raise GoogleNotAuthorizedError(NOT_CONNECTED_REASON, accounts, user_id) from None
    credentials = Credentials.from_authorized_user_info(json.loads(token_json))
    if not credentials.valid and credentials.refresh_token:
        try:
            credentials.refresh(Request())
        except RefreshError:
            raise GoogleNotAuthorizedError(EXPIRED_REASON, accounts, user_id) from None
        accounts.update_token(user_id, CONNECTOR_ID, credentials.to_json())
    if not credentials.valid:
        raise GoogleNotAuthorizedError(EXPIRED_REASON, accounts, user_id)
    if not credentials.has_scopes(required_scopes):
        raise GoogleNotAuthorizedError(MISSING_SCOPE_REASON, accounts, user_id)
    return build(api, version, credentials=credentials, cache_discovery=False)
