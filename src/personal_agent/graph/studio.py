from personal_agent.config import load_settings
from personal_agent.graph.assistant import build_chat_nodes
from personal_agent.graph.briefing import BriefingNodes, build_briefing_graph
from personal_agent.graph.chat import build_chat_graph
from personal_agent.graph.models import build_models
from personal_agent.graph.onboarding import Onboarding
from personal_agent.services import build_services
from personal_agent.storage.memory import build_in_memory_storage
from personal_agent.tools.mcp import McpToolset

_settings = load_settings()
_services = build_services(_settings, storage=build_in_memory_storage())
_models = build_models(_settings)

chat = build_chat_graph(build_chat_nodes(_services, _models, McpToolset(), Onboarding(_services)))
briefing = build_briefing_graph(BriefingNodes(_services, _models.plain()))
