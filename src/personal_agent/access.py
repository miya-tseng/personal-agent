from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import SystemMessage, ToolMessage

OWNER_ONLY_MESSAGE = "這個功能只開放給 Buddy 的主人使用。"


class AccessControlMiddleware(AgentMiddleware):
    def __init__(self, owner_only_tools: set[str], guest_system_prompt: str):
        super().__init__()
        self._owner_only_tools = owner_only_tools
        self._guest_system_prompt = guest_system_prompt

    def _is_guest(self, runtime) -> bool:
        context = getattr(runtime, "context", None)
        return not getattr(context, "is_owner", False)

    def _guest_request(self, request):
        tools = [tool for tool in request.tools if getattr(tool, "name", None) not in self._owner_only_tools]
        return request.override(tools=tools, system_message=SystemMessage(content=self._guest_system_prompt))

    def wrap_model_call(self, request, handler):
        return handler(self._guest_request(request) if self._is_guest(request.runtime) else request)

    async def awrap_model_call(self, request, handler):
        return await handler(self._guest_request(request) if self._is_guest(request.runtime) else request)

    def _blocked(self, request) -> ToolMessage | None:
        if request.tool_call["name"] in self._owner_only_tools and self._is_guest(request.runtime):
            return ToolMessage(content=OWNER_ONLY_MESSAGE, tool_call_id=request.tool_call["id"])
        return None

    def wrap_tool_call(self, request, handler):
        return self._blocked(request) or handler(request)

    async def awrap_tool_call(self, request, handler):
        return self._blocked(request) or await handler(request)
