"""Every customer turn must run through the compiled LangGraph, not around it."""

from app.agent.graph import END, SahayakAgent, routeByPhase


def test_every_turn_is_a_langgraph_invoke(monkeypatch):
    agent = SahayakAgent()
    calls: list[str] = []
    real_invoke = agent.workflow.invoke

    def spy(state, config=None, **kwargs):
        calls.append(state.get("phase"))
        return real_invoke(state, config=config, **kwargs)

    monkeypatch.setattr(agent.workflow, "invoke", spy)

    state = agent.initializeCall({"sessionId": "g-1", "accountId": "ACC-CHQ-HARDIK", "messages": []})
    for text in ("હા, બોલો", "7294", "આ ચાર્જ કેમ લાગ્યો?"):
        state.pop("lastAgentReply", None)
        state["lastUserText"] = text
        state = agent.processTurn(state)

    assert calls == ["greet", "consent", "verify", "conversation"]
    assert state["verified"] is True and state["phase"] == "conversation"


def test_graph_has_all_call_steps_and_routes_by_phase():
    nodes = set(SahayakAgent().workflow.get_graph().nodes)
    assert {"GreetNode", "ConsentNode", "VerifyNode", "FetchNode", "ExplainNode",
            "ConversationNode", "ManagerJoinNode", "HandoffNode", "EndNode"} <= nodes

    assert routeByPhase({"phase": "consent"}) == "ConsentNode"
    assert routeByPhase({"phase": "verify"}) == "VerifyNode"
    assert routeByPhase({"phase": "conversation"}) == "ConversationNode"
    assert routeByPhase({"phase": "handoff_connecting"}) == "ManagerJoinNode"
    # Once a human has the call, the AI never answers again
    assert routeByPhase({"phase": "conversation", "callMode": "human"}) == "HandoffNode"
    assert routeByPhase({"phase": "something-else"}) == END
