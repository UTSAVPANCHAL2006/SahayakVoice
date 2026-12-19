"""
LangGraph StateGraph for Sahayak Voice.
One state machine powers all 5 banking cases, and EVERY customer turn runs
through it with `workflow.invoke(...)`.

HOW TO READ THIS GRAPH:
A phone call waits for the customer after every reply, so one invoke = one
turn. The graph starts at a router that looks at the call's phase, runs the
node for that phase, and stops at END until the customer speaks again.

    START ─ routeByPhase ─┬─ greet              → GreetNode        → END
                          ├─ consent            → ConsentNode      → END
                          ├─ verify             → VerifyNode ─┬─ verified → FetchNode → ExplainNode → END
                          │                                   └─ not yet / failed → END
                          ├─ explain/conversation → ConversationNode → END
                          ├─ handoff_connecting → ManagerJoinNode  → END   (manager speaks first)
                          ├─ handoff / human    → HandoffNode      → END
                          └─ end                → EndNode          → END

Where the call goes next (verify again, conversation, handoff, end) is decided
inside the nodes by setting `phase`; the router reads it on the next turn.
"""

from __future__ import annotations

from typing import Any, Literal

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph

from app.agent.nodes.consent import getConsent
from app.agent.nodes.conversation import handleConversation
from app.agent.nodes.end import endCall
from app.agent.nodes.explain import explainIssue
from app.agent.nodes.fetch import fetchAccount
from app.agent.nodes.greet import greetCustomer
from app.agent.nodes.handoff import handleHandoff, startHumanConversation
from app.agent.nodes.verify import verifyCustomer
from app.agent.state import CallState
from app.agent.turn_guard import maskSecrets


def _db(config: RunnableConfig | None) -> Any:
    """The bank data source travels in the run config, not in the call state."""
    return ((config or {}).get("configurable") or {}).get("db")


# ── Nodes ─────────────────────────────────────────────────────────────────────
# Each node runs one existing step and returns only the fields it changed;
# LangGraph merges them into the call state.

def greetStep(state: CallState, config: RunnableConfig = None) -> dict[str, Any]:
    return greetCustomer(state, _db(config))


def consentStep(state: CallState, config: RunnableConfig = None) -> dict[str, Any]:
    return getConsent(state, _db(config))


def verifyStep(state: CallState, config: RunnableConfig = None) -> dict[str, Any]:
    return verifyCustomer(state, _db(config))


def fetchStep(state: CallState, config: RunnableConfig = None) -> dict[str, Any]:
    return fetchAccount(state, _db(config))


def explainStep(state: CallState, config: RunnableConfig = None) -> dict[str, Any]:
    return explainIssue(state, _db(config))


def conversationStep(state: CallState, config: RunnableConfig = None) -> CallState:
    patch = handleConversation(state, _db(config))
    updated = {**state, **patch}
    # Where the call goes after this answer: same rules as the graph's routing
    next_target = routeAfterConversation(updated)
    if next_target == "HandoffNode":
        updated["phase"] = "handoff_connecting"
    elif next_target == "EndNode":
        updated["phase"] = "end"
    else:
        updated["phase"] = "conversation"
    return updated


def managerJoinStep(state: CallState, config: RunnableConfig = None) -> dict[str, Any]:
    """The manager picks up the call and speaks first."""
    return startHumanConversation(state, _db(config))


def handoffStep(state: CallState, config: RunnableConfig = None) -> dict[str, Any]:
    return handleHandoff(state, _db(config))


def endStep(state: CallState, config: RunnableConfig = None) -> dict[str, Any]:
    return endCall(state, _db(config))


# ── Routing ───────────────────────────────────────────────────────────────────

def routeByPhase(state: CallState) -> str:
    """Entry edge: which node handles this customer turn."""
    phase = state.get("phase", "consent")
    mode = state.get("callMode", "ai")

    if phase == "handoff_connecting":
        return "ManagerJoinNode"
    # Once the manager has the call, the AI never answers again
    if mode == "human" or phase == "handoff":
        return "HandoffNode"
    if phase == "greet":
        return "GreetNode"
    if phase == "consent":
        return "ConsentNode"
    if phase == "verify":
        return "VerifyNode"
    if phase in ("explain", "conversation"):
        return "ConversationNode"
    if phase == "end":
        return "EndNode"
    return END


def routeAfterVerify(state: CallState) -> Literal["FetchNode", "__end__"]:
    """Verified in this turn: fetch and explain right away, in the same reply."""
    if state.get("verified") and state.get("phase") == "fetch":
        return "FetchNode"
    return END  # wrong digits (ask again next turn) or 3 failures (call ended)


def routeAfterConversation(state: CallState) -> Literal["ConversationNode", "HandoffNode", "EndNode"]:
    """Customer asked for a manager → handoff; said goodbye → end; else keep talking."""
    if state.get("callEnded") or state.get("phase") == "end":
        return "EndNode"
    if state.get("handoffRequested") or state.get("phase") in ("handoff", "handoff_connecting"):
        return "HandoffNode"
    return "ConversationNode"


# ── StateGraph ────────────────────────────────────────────────────────────────

NODE_FOR_PHASE = {
    "GreetNode": "GreetNode",
    "ConsentNode": "ConsentNode",
    "VerifyNode": "VerifyNode",
    "ConversationNode": "ConversationNode",
    "ManagerJoinNode": "ManagerJoinNode",
    "HandoffNode": "HandoffNode",
    "EndNode": "EndNode",
    END: END,
}


def buildWorkflow():
    """Builds and compiles the call's LangGraph StateGraph."""
    graph = StateGraph(CallState)

    graph.add_node("GreetNode", greetStep)
    graph.add_node("ConsentNode", consentStep)
    graph.add_node("VerifyNode", verifyStep)
    graph.add_node("FetchNode", fetchStep)
    graph.add_node("ExplainNode", explainStep)
    graph.add_node("ConversationNode", conversationStep)
    graph.add_node("ManagerJoinNode", managerJoinStep)
    graph.add_node("HandoffNode", handoffStep)
    graph.add_node("EndNode", endStep)

    graph.add_conditional_edges(START, routeByPhase, NODE_FOR_PHASE)
    graph.add_conditional_edges("VerifyNode", routeAfterVerify, {"FetchNode": "FetchNode", END: END})
    graph.add_edge("FetchNode", "ExplainNode")

    # Every other node ends the turn: the customer speaks next
    for node in ("GreetNode", "ConsentNode", "ExplainNode", "ConversationNode",
                 "ManagerJoinNode", "HandoffNode", "EndNode"):
        graph.add_edge(node, END)

    return graph.compile()


# ── Runtime (used by the WebSocket call loop and the tests) ───────────────────

def maskTurnInPlace(state: CallState) -> None:
    """Masks secrets in this turn's text (the session already does it; this keeps every caller safe)."""
    text = state.get("lastUserText") or ""
    masked, found = maskSecrets(text)
    if not found:
        return
    state["lastUserText"] = masked
    msgs = list(state.get("messages") or [])
    if msgs and msgs[-1].get("role") == "user":
        msgs[-1] = {**msgs[-1], "content": maskSecrets(msgs[-1].get("content") or "")[0]}
        state["messages"] = msgs


class SahayakAgent:
    """Runs one customer turn at a time through the compiled graph."""

    def __init__(self) -> None:
        self.workflow = buildWorkflow()

    def runGraph(self, state: CallState, db: Any = None) -> CallState:
        result = self.workflow.invoke(state, config={"configurable": {"db": db}})
        # invoke returns the full state; keep any extra fields the caller set
        updated = {**state, **result}
        self.recordTurnReply(updated)
        return updated

    def initializeCall(self, state: CallState, db: Any = None) -> CallState:
        """Starts the call: loads the account snapshot, then GreetNode speaks."""
        snap = state.get("snapshot") or state.get("accountFacts") or {}
        if not snap:
            from app.tools.banking import getAccountSnapshot
            snap = getAccountSnapshot(state.get("accountId", "ACC-LIEN-PRIYA"), db)
            state["snapshot"] = snap
            state["accountFacts"] = snap
            state["customerName"] = snap.get("customerName", "ગ્રાહક")
            state["caseType"] = snap.get("primaryIssue", "")

        return self.runGraph({**state, "phase": "greet"}, db)

    def processTurn(self, state: CallState, db: Any = None) -> CallState:
        """One customer turn: the graph routes it to the node for the call's phase."""
        if routeByPhase(state) == END:
            return state  # unknown phase: nothing to do
        maskTurnInPlace(state)
        return self.runGraph(state, db)

    @staticmethod
    def recordTurnReply(state: CallState) -> None:
        """Appends assistant message to transcript if reply is present."""
        reply = (state.get("lastAgentReply") or "").strip()
        speaker = state.get("speaker") or "Sahayak"
        if reply:
            msgs = list(state.get("messages") or [])
            msgs.append({
                "role": "assistant",
                "speaker": speaker,
                "content": reply,
            })
            state["messages"] = msgs
