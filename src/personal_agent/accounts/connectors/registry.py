from personal_agent.config import Settings
from personal_agent.accounts.connectors.base import Connector
from personal_agent.accounts.connectors.google import GoogleConnector


def build_connectors(settings: Settings) -> dict[str, Connector]:
    connectors: list[Connector] = [
        GoogleConnector(settings.google_oauth_client_id, settings.google_oauth_client_secret),
    ]
    return {connector.id: connector for connector in connectors}
