import json

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

from personal_agent.accounts.service import AccountService, NotConnectedError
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
NOT_CONNECTED_MESSAGE = (
    "使用者還沒連結 Google 帳號。請呼叫 connect_account(connector_id=\"google\") 取得授權連結，"
    "把連結傳給使用者，並說明點開後登入 Google、按允許即可。"
)
MISSING_SCOPE_MESSAGE = (
    "使用者連結 Google 時沒有勾選這項權限。請呼叫 connect_account(connector_id=\"google\") 取得新的授權連結，"
    "請他重新授權並勾選全部權限。"
)
EXPIRED_MESSAGE = "使用者的 Google 授權已失效。請呼叫 connect_account(connector_id=\"google\") 取得新的授權連結請他重新授權。"


class GoogleNotAuthorizedError(RuntimeError):
    pass


def google_service(accounts: AccountService, user_id: str, api: str, version: str, required_scopes: list[str]):
    try:
        token_json = accounts.load_token(user_id, CONNECTOR_ID)
    except NotConnectedError:
        raise GoogleNotAuthorizedError(NOT_CONNECTED_MESSAGE) from None
    credentials = Credentials.from_authorized_user_info(json.loads(token_json))
    if not credentials.valid and credentials.refresh_token:
        try:
            credentials.refresh(Request())
        except RefreshError:
            raise GoogleNotAuthorizedError(EXPIRED_MESSAGE) from None
        accounts.update_token(user_id, CONNECTOR_ID, credentials.to_json())
    if not credentials.valid:
        raise GoogleNotAuthorizedError(EXPIRED_MESSAGE)
    if not credentials.has_scopes(required_scopes):
        raise GoogleNotAuthorizedError(MISSING_SCOPE_MESSAGE)
    return build(api, version, credentials=credentials, cache_discovery=False)
