from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from personal_agent.graph.chat_nodes import ChatNodes
from personal_agent.graph.state import ChatState, TurnContext, TurnInput

ChatGraph = CompiledStateGraph[ChatState, TurnContext, TurnInput, ChatState]


def build_chat_graph(nodes: ChatNodes, checkpointer: BaseCheckpointSaver | None = None) -> ChatGraph:
    graph = StateGraph[ChatState, TurnContext, TurnInput, ChatState](
        ChatState, context_schema=TurnContext, input_schema=TurnInput
    )

    graph.add_node("onboarding", nodes.onboarding)
    graph.add_node("fetch_schedule", nodes.fetch_schedule)
    graph.add_node("add_user_message", nodes.add_user_message)
    graph.add_node("summarize", nodes.summarize)
    graph.add_node("agent", nodes.agent)
    graph.add_node("confirm", nodes.confirm, destinations=("tools", "agent"))
    graph.add_node("tools", nodes.tool_node)
    graph.add_node("collect_schedule", nodes.collect_schedule)

    graph.add_conditional_edges(START, nodes.route_input, ["onboarding", "fetch_schedule", "add_user_message", END])
    graph.add_edge("onboarding", END)
    graph.add_conditional_edges("fetch_schedule", nodes.route_after_schedule, ["add_user_message", END])
    graph.add_conditional_edges("add_user_message", nodes.route_after_user_message, ["summarize", "agent"])
    graph.add_edge("summarize", "agent")
    graph.add_conditional_edges("agent", nodes.route_after_agent, ["confirm", "tools", END])
    graph.add_edge("tools", "collect_schedule")
    graph.add_edge("collect_schedule", "agent")

    return graph.compile(checkpointer=checkpointer, name="buddy-chat")
