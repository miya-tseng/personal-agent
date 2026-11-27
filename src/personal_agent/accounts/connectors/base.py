from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class AuthorizedAccount:
    token_json: str
    account_label: str
    scopes: list[str]


class Connector(Protocol):
    id: str
    display_name: str

    @property
    def is_configured(self) -> bool: ...

    def authorization_url(self, state: str, code_verifier: str, redirect_uri: str) -> str: ...

    def exchange_code(self, code: str, code_verifier: str, redirect_uri: str) -> AuthorizedAccount: ...

    def revoke(self, token_json: str) -> None: ...
