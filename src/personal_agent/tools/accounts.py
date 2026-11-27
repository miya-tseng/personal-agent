from langchain.tools import ToolRuntime, tool
from langchain_core.tools import BaseTool

from personal_agent.accounts.service import AccountLinkError
from personal_agent.context import UserContext
from personal_agent.services import Services

DAILY_BRIEFING_PREFERENCE = "daily_briefing"
HOME_CITY_PREFERENCE = "home_city"


def daily_briefing_enabled(services: Services, user_id: str) -> bool:
    preferences = services.storage.preferences.get(user_id)
    return preferences.get(DAILY_BRIEFING_PREFERENCE, services.settings.is_owner(user_id))


def home_city(services: Services, user_id: str) -> str:
    return services.storage.preferences.get(user_id).get(HOME_CITY_PREFERENCE) or services.settings.default_city


def build_account_tools(services: Services) -> list[BaseTool]:
    accounts = services.accounts
    connector_names = "、".join(f"{connector.id}（{connector.display_name}）" for connector in accounts.connectors.values())

    @tool(description=f"Create a one-time authorization link (valid 10 minutes) for the user to connect an external account. Available connector_id: {connector_names}. Send the link to the user and tell them to open it, sign in and allow access.")
    def connect_account(connector_id: str, runtime: ToolRuntime[UserContext]) -> str:
        try:
            link = accounts.create_link(runtime.context.user_id, connector_id)
        except AccountLinkError as error:
            return str(error)
        display_name = accounts.connectors[connector_id].display_name
        return f"{display_name} 授權連結（10 分鐘內有效，只能用一次）：{link}"

    @tool
    def list_connected_accounts(runtime: ToolRuntime[UserContext]) -> str:
        """List which external accounts the user has connected."""
        connections = accounts.connected_accounts(runtime.context.user_id)
        if not connections:
            return "使用者還沒有連結任何帳號。"
        names = {connector.id: connector.display_name for connector in accounts.connectors.values()}
        return "\n".join(
            f"{names.get(connection.connector_id, connection.connector_id)}：{connection.account_label}（連結於 {connection.linked_at[:10]}）"
            for connection in connections
        )

    @tool
    def disconnect_account(connector_id: str, runtime: ToolRuntime[UserContext]) -> str:
        """Disconnect an external account and delete its stored authorization. The system asks the user to confirm before this runs."""
        if accounts.disconnect(runtime.context.user_id, connector_id):
            return f"已取消連結 {connector_id}，授權已刪除。"
        return f"使用者沒有連結 {connector_id}。"

    @tool
    def set_daily_briefing(enabled: bool, runtime: ToolRuntime[UserContext]) -> str:
        """Turn the user's daily morning briefing push message on or off."""
        services.storage.preferences.update(runtime.context.user_id, {DAILY_BRIEFING_PREFERENCE: enabled})
        return "已開啟每天早上 8 點的早安摘要。" if enabled else "已關閉早安摘要。"

    @tool
    def set_home_city(city: str, runtime: ToolRuntime[UserContext]) -> str:
        """Save the city the user usually lives in. It is used for weather questions without a place and for the morning briefing."""
        services.storage.preferences.update(runtime.context.user_id, {HOME_CITY_PREFERENCE: city.strip()})
        return f"好，之後天氣預設查「{city.strip()}」。"

    @tool
    def get_home_city(runtime: ToolRuntime[UserContext]) -> str:
        """Get the city the user usually lives in, for weather questions that do not name a place."""
        return home_city(services, runtime.context.user_id)

    return [connect_account, list_connected_accounts, disconnect_account, set_daily_briefing, set_home_city, get_home_city]
