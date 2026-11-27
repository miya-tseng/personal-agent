import json
import os

import httpx
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from personal_agent.accounts.connectors.base import AuthorizedAccount

CALENDAR_READ_SCOPE = "https://www.googleapis.com/auth/calendar.readonly"
CALENDAR_WRITE_EVENTS_SCOPE = "https://www.googleapis.com/auth/calendar.events"
GMAIL_READ_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
GMAIL_COMPOSE_SCOPE = "https://www.googleapis.com/auth/gmail.compose"
SCOPES = [CALENDAR_READ_SCOPE, CALENDAR_WRITE_EVENTS_SCOPE, GMAIL_READ_SCOPE, GMAIL_COMPOSE_SCOPE]
AUTH_URI = "https://accounts.google.com/o/oauth2/auth"
TOKEN_URI = "https://oauth2.googleapis.com/token"
REVOKE_URI = "https://oauth2.googleapis.com/revoke"
REVOKE_TIMEOUT_SECONDS = 10

os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")


class GoogleConnector:
    id = "google"
    display_name = "Google（行事曆、Gmail）"

    def __init__(self, client_id: str, client_secret: str):
        self._client_id = client_id
        self._client_secret = client_secret

    @property
    def is_configured(self) -> bool:
        return bool(self._client_id and self._client_secret)

    def _flow(self, code_verifier: str, redirect_uri: str) -> Flow:
        client_config = {
            "web": {
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "auth_uri": AUTH_URI,
                "token_uri": TOKEN_URI,
            }
        }
        return Flow.from_client_config(
            client_config,
            scopes=SCOPES,
            redirect_uri=redirect_uri,
            code_verifier=code_verifier,
            autogenerate_code_verifier=False,
        )

    def authorization_url(self, state: str, code_verifier: str, redirect_uri: str) -> str:
        url, _ = self._flow(code_verifier, redirect_uri).authorization_url(
            state=state,
            access_type="offline",
            prompt="consent",
            include_granted_scopes="true",
        )
        return url

    def exchange_code(self, code: str, code_verifier: str, redirect_uri: str) -> AuthorizedAccount:
        flow = self._flow(code_verifier, redirect_uri)
        flow.fetch_token(code=code)
        credentials = flow.credentials
        if not isinstance(credentials, Credentials):
            raise TypeError("Unexpected Google credentials type")
        granted_scopes = list(credentials.granted_scopes or credentials.scopes or [])
        return AuthorizedAccount(
            token_json=credentials.to_json(),
            account_label=self._account_label(credentials, granted_scopes),
            scopes=granted_scopes,
        )

    @staticmethod
    def _account_label(credentials: Credentials, granted_scopes: list[str]) -> str:
        if GMAIL_READ_SCOPE not in granted_scopes:
            return "Google 帳號"
        try:
            profile = build("gmail", "v1", credentials=credentials, cache_discovery=False).users().getProfile(userId="me").execute()
        except (HttpError, OSError):
            return "Google 帳號"
        return profile.get("emailAddress", "Google 帳號")

    @staticmethod
    def revoke(token_json: str) -> None:
        token_info = json.loads(token_json)
        token = token_info.get("refresh_token") or token_info.get("token")
        if token:
            httpx.post(REVOKE_URI, params={"token": token}, timeout=REVOKE_TIMEOUT_SECONDS)
