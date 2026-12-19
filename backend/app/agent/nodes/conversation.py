"""
Conversation Node for Sahayak Voice.
The single, common conversational intelligence engine for all 5 banking cases.
Handles arbitrary questions, multi-part inquiries, follow-ups, and objections.
"""

from __future__ import annotations

from app.agent.names import gujaratiDocs, gujaratiPart, salute

import re
from typing import Any
from app.agent.memory import getMemorySummary, updateCallMemory
from app.agent.state import CallState
from app.llm.client import callLlmJson
from app.prompts.conversation import CONVERSATION_SYSTEM_PROMPT, buildConversationUserPayload
from app.prompts.end import buildCallEndReply
from app.prompts.fetch import formatAccountFactsForLlm
from app.agent.case_rules import getCaseRules
from app.agent.grounding import groundedReplyForQuestion, isChargeDiscrepancyQuestion
from app.tools.banking import executeBankingTool
from app.tools.definitions import BANKING_TOOL_DEFINITIONS
from app.agent.turn_guard import classifyTurn
from app.prompts.guard import (
    buildIdentityReply,
    buildInjectionReply,
    buildNotHeardReply,
    buildOffTopicReply,
    buildSecretQuestionReply,
    buildSecretSharedReply,
)

# Turn guard kinds -> the fixed reply spoken instead of calling the LLM.
GUARD_REPLIES = {
    "empty": buildNotHeardReply,
    "secret_shared": buildSecretSharedReply,
    "secret_question": buildSecretQuestionReply,
    "injection": buildInjectionReply,
    "identity": buildIdentityReply,
    "off_topic": buildOffTopicReply,
}

# Exactly the tools the LLM is offered. (These names used to be camelCase
# names that matched no tool, so every tool call was silently dropped.)
ALLOWED_BANKING_TOOLS = {d["function"]["name"] for d in BANKING_TOOL_DEFINITIONS}


# ──────────────────────────────────────────────────────────────────────────────
# T4: Tool Definition Pruning
# Detects if customer explicitly requests a bankable ACTION.
# Only then do we pass the full BANKING_TOOL_DEFINITIONS to the LLM.
# Conversational turns (questions, follow-ups, objections) get clean JSON mode
# → saves 200-300ms OpenAI tool schema parsing overhead per turn.
# ──────────────────────────────────────────────────────────────────────────────

_ACTION_KEYWORDS_GU = [
    # Complaint / service request
    "ફરિયાદ", "ફરિયાદ નોंधो", "ફરિયાદ નોंधાव", "ફરિયાદ નoнdhav",
    "ફક્ત", "અરજી", "application", "request", "request karo", "nondho",
    "complaint", "नोंध", "service request", "tichet", "ticket",
    # Transaction list
    "transaction", "ट्रांजेक्शन", "vyavahar", "vyavhaar", "recent",
    "last few", "chhelo", "posatamo", "previous",
]

_ACTION_KEYWORDS_EN = [
    "register", "file", "complaint", "request", "transaction",
    "statement", "recent", "history", "log", "list",
]


def needsTools(user_text: str) -> bool:
    """
    T4: Returns True only when customer explicitly requests a bankable action.
    Keeps tool schema out of 90%+ of conversational turns.
    """
    t = (user_text or "").lower()
    return (
        any(kw in t for kw in _ACTION_KEYWORDS_GU) or
        any(kw in t for kw in _ACTION_KEYWORDS_EN)
    )


# "Don't want a manager" must not trigger a transfer.
_NEGATION_PATTERN = re.compile(
    r"(nahi|nahin|nai|nathi|don'?t|do not|no need|not needed|જરૂર નથી|નથી જોઈ|નહીં|નહિ|ના જોઈએ)"
)


def isManagerRequest(text: str) -> bool:
    """Detects if customer asks for a human manager or supervisor."""
    t = (text or "").lower()
    gujarati_patterns = ["મેનેજર", "અધિકારી", "સુપરવાઇઝર", "માણસ સાથે", "સાહેબ સાથે વાત"]
    # "transfer" is left out on purpose: "money transfer" is a banking question.
    english_words = ["manager", "human", "supervisor", "officer", "agent"]
    asked = (
        any(p in t for p in gujarati_patterns)
        or any(re.search(rf"\b{w}\b", t) for w in english_words)
        or bool(re.search(r"\btransfer (my |this |the )?call\b|\bconnect me\b", t))
    )
    return asked and not _NEGATION_PATTERN.search(t)


# A goodbye word followed by a new question is not the end of the call.
_OPEN_QUESTION_PATTERN = re.compile(
    r"(\?|\bbut\b|\bone more\b|\bquestion\b|\bwhy\b|\bhow\b|\bwhat\b|\bwhen\b|"
    r"પણ|સવાલ|પ્રશ્ન|કેમ|શું|ક્યારે|કેટલ|કેવી|કેવ|kem|shu|ketla|kyare|pan\b)"
)


def hasOpenQuestion(text: str) -> bool:
    return bool(_OPEN_QUESTION_PATTERN.search((text or "").lower()))


def isCallEndSignal(text: str) -> bool:
    """Detects if customer has no more questions or wants to end the call."""
    t = (text or "").lower().strip()
    exact_ends = {
        "na", "nah", "no", "nahi", "ના", "નહિ", "નથી",
        "vandho nai", "વાંધો નહિ", "વાંધો નથી",
        "ok", "ઓકે", "okay", "ok sir", "ઓકે સર", "ok aabhar", "ઠીક છે", "thik chhe",
    }
    if t in exact_ends:
        return True
    if hasOpenQuestion(t):
        return False
    signals = [
        "આભાર", "સમજાઈ ગયું", "કાંઈ નથી", "થેન્ક્સ", "થેન્ક યુ", "બસ એટલું જ", "કંઈ નહિ", "વાંધો નથી", "વાંધો નહિ",
        "thanks", "thank you", "bye", "samjai gayu", "kain nathi", "all good", "no more", "vandho nai", "vandho nahi",
        "kai nathi", "kai nahi", "aabhar", "abhar", "aabhaar", "dhanyavad", "ધન્યવાદ",
    ]
    return any(s in t for s in signals)


def fallbackConversationalReply(
    user_text: str,
    snapshot: dict[str, Any],
    customer_name: str,
) -> str:
    """
    Robust grounded fallback reply if LLM is unavailable or offline.
    Directly answers questions about amounts, reasons, procedures, and scam concerns.
    """
    name = customer_name.split()[0] if customer_name else "ગ્રાહક"
    t = (user_text or "").lower()
    issue = (snapshot.get("primaryIssue") or "").upper()
    avail = snapshot.get("availableBalanceInr", 0)
    ledger = snapshot.get("ledgerBalanceInr", 0)
    hold = snapshot.get("holdAmountInr", 0)

    # Multi-part check: scam / OTP concern
    scam_clarification = ""
    if any(k in t for k in ("scam", "ફ્રોડ", "છેતરપિંડી", "otp", "pin", "સુરક્ષા")):
        scam_clarification = " સહાયક બેંક તમારી પાસેથી ક્યારેય OTP કે PIN નથી માંગતી, આ સત્તાવાર બેંક અપડેટ છે."

    # Question about available balance or amounts
    if any(k in t for k in ("બેલેન્સ", "રૂપિયા", "કેટલા", "balance", "amount", "ketla", "paise")):
        return f"{salute(name)}, તમારા ખાતાનું કુલ લેજર બેલેન્સ ₹{ledger:,} છે અને તમે વાપરી શકો તેવું ઉપલબ્ધ બેલેન્સ ₹{avail:,} છે.{scam_clarification}"

    # Case-specific reason queries
    if "CHEQUE" in issue:
        cheque = snapshot.get("cheque") or {}
        chq_no = cheque.get("chequeNumber", "")
        amt = cheque.get("amountInr") or 0
        chg = cheque.get("chargesInr") or 0
        t = (user_text or "").lower()
        # Handle WHY charge is different / discrepancy question
        if isChargeDiscrepancyQuestion(user_text) or any(k in t for k in ("kem", "kyu", "why", "કેમ", "reason", "karano")):
            return (
                f"{salute(name)}, તમારો સવાલ બિલકુલ વાજબી છે. RBI ની જૂની ગાઇડલાઇન મુજબ નાની રકમના ચેક માટે ચાર્જ ઓછો હતો. "
                f"હવે ₹{amt:,} જેવી મોટી રકમના ચેક બાઉન્સ માટે RBIએ ચાર્જ ₹{chg:,} નક્કી કર્યો છે. "
                f"જો ચેક ફરી બાઉન્સ થાય તો ચાર્જ વધુ હોઈ શકે. અત્યારે ₹{chg:,} ચાર્જ અને ₹{amt:,} જમા કરાવીને પેમેન્ટ હલ કરવું સારું રહેશે.{scam_clarification}"
            )
        return (
            f"{salute(name)}, તમે આપેલો ચેક નંબર {chq_no}, રકમ ₹{amt:,}, ખાતામાં અપૂરતા બેલેન્સના લીધે રિટર્ન થયો છે. "
            f"તેનો ચાર્જ ₹{chg:,} લાગ્યો છે. તમે ખાતામાં જરૂરી રકમ જમા કરીને ચૂકવણી કરી શકો છો.{scam_clarification}"
        )

    if "LIEN" in issue:
        lien = snapshot.get("lienDetails") or {}
        amt = lien.get("lienAmount") or snapshot.get("holdAmountInr") or 0
        ref = lien.get("referenceNumber", "")
        return (
            f"{salute(name)}, આવકવેરા વિભાગના નોટિસ સંદર્ભ {ref} મુજબ ₹{amt:,} ની રકમ પર લિયન લાગેલી છે. "
            f"પરંતુ તમારા બાકીના ₹{avail:,} સંપૂર્ણ વાપરી શકાય તેવા છે.{scam_clarification}"
        )

    if "HOLD" in issue:
        hold_dt = snapshot.get("holdDetails") or {}
        ref = hold_dt.get("referenceNumber", "")
        return (
            f"{salute(name)}, સંદર્ભ {ref} હેઠળના UPI સેટલમેન્ટ વ્યવહારની સુરક્ષા ચકાસણી માટે ₹{hold:,} ની રકમ હોલ્ડમાં છે. "
            f"સામાન્ય રીતે ૨ કાર્યકારી દિવસમાં આ રકમ ક્લિયર થઈ જશે.{scam_clarification}"
        )

    if "FREEZE" in issue:
        freeze_dt = snapshot.get("freezeDetails") or {}
        docs = gujaratiDocs(freeze_dt.get("requiredDocuments") or "Aadhaar Card, PAN Card")
        return (
            f"{salute(name)}, કેવાયસી (KYC) રી-વેરિફિકેશન બાકી હોવાથી ડેબિટ ફ્રીઝ છે. "
            f"તમે {docs} સાથે નજીકની બ્રાન્ચમાં જઈને તરત અનફ્રીઝ કરાવી શકો છો.{scam_clarification}"
        )

    if "INOPERATIVE" in issue:
        return (
            f"{salute(name)}, ૨ વર્ષથી ખાતામાં વ્યવહાર ન થવાથી આ ખાતું નિષ્ક્રિય થયું છે. "
            f"હોમ બ્રાન્ચમાં કેવાયસી ફોર્મ જમા કરાવવાથી ખાતું વિનામૂલ્યે ફરી સક્રિય થઈ જશે.{scam_clarification}"
        )

    return f"{salute(name)}, તમારા ખાતા બાબતે હું બીજી કઈ વિગત સમજાવું?{scam_clarification}"


def prepareConversationContext(state: CallState) -> tuple[dict[str, Any], dict[str, Any], str, dict[str, Any], str]:
    """Extracts facts, dynamic rules, and memory to build LLM context payload."""
    user_text = (state.get("lastUserText") or "").strip()
    snap = state.get("snapshot") or state.get("accountFacts") or {}
    customer_name = state.get("customerName") or snap.get("customerName") or "ગ્રાહક"
    proof = dict(state.get("proof") or {})

    account_facts_str = formatAccountFactsForLlm(snap)
    transcript_str = getMemorySummary(proof)
    mem = proof.get("callMemory") or {}
    last_answer = mem.get("lastAgentAnswer") or state.get("lastAnswer") or ""
    recent_messages = list(state.get("messages") or [])
    resolved_topics = list(proof.get("resolvedTopics") or mem.get("resolvedTopics") or [])
    case_rules = getCaseRules(snap, customer_name)

    payload = buildConversationUserPayload(
        user_text, account_facts_str, transcript_str, customer_name,
        last_answer=last_answer, recent_messages=recent_messages,
        case_rules=case_rules, resolved_topics=resolved_topics,
    )
    return payload, snap, customer_name, proof, last_answer


def executeLlmReasoning(
    payload: dict[str, Any],
    snap: dict[str, Any],
    proof: dict[str, Any],
) -> tuple[str, bool, bool, dict[str, Any]]:
    """
    Invokes LLM with or without banking tools.
    T4: Tool Definition Pruning — tools are only injected when the customer
    explicitly requests an action (complaint, transactions). Conversational
    turns use clean JSON mode → ~200-300ms faster per turn on OpenAI.
    """
    user_text = payload.get("CUSTOMER_MESSAGE", "")

    # T4: Decide whether this turn needs the full tool schema
    tools_for_this_turn = BANKING_TOOL_DEFINITIONS if needsTools(user_text) else None

    llm_result = callLlmJson(
        system_prompt=CONVERSATION_SYSTEM_PROMPT,
        user_payload=payload,
        tools=tools_for_this_turn,
    )

    if not isinstance(llm_result, dict):
        llm_result = {}

    tool_results: dict[str, Any] = {}
    for tc in llm_result.get("tools_to_call", []):
        t_name = str(tc.get("name") or "").strip()
        if t_name not in ALLOWED_BANKING_TOOLS:
            continue
        t_args = tc.get("arguments") or {}
        t_res = executeBankingTool(t_name, t_args, snap)
        tool_results[t_name] = t_res
        proof[f"tool_{t_name}"] = t_res
        if isinstance(t_res, dict) and t_res.get("caseRef"):
            proof["caseRef"] = t_res["caseRef"]

    # A tool-calling response usually has no spoken reply yet: give the model
    # the tool results and ask again (without tools) for the reply.
    if tool_results and not (llm_result.get("reply") or "").strip():
        follow_up = callLlmJson(
            system_prompt=CONVERSATION_SYSTEM_PROMPT,
            user_payload={**payload, "TOOL_RESULTS": tool_results},
        )
        if isinstance(follow_up, dict) and follow_up:
            llm_result = {**llm_result, **follow_up}

    agent_reply = (llm_result.get("reply") or "").strip()
    wants_manager = bool(llm_result.get("wants_manager"))
    wants_end = bool(llm_result.get("wants_end"))
    return agent_reply, wants_manager, wants_end, proof


def detectCustomerIntents(
    user_text: str,
    llm_wants_manager: bool,
    llm_wants_end: bool,
) -> tuple[bool, bool]:
    """Reconciles LLM intent decisions with deterministic post-LLM safety nets."""
    wants_manager = llm_wants_manager
    wants_end = llm_wants_end

    if not wants_manager and isManagerRequest(user_text):
        wants_manager = True

    if not wants_end and isCallEndSignal(user_text):
        wants_end = True

    return wants_manager, wants_end


def resolveAgentReply(
    raw_reply: str,
    user_text: str,
    snap: dict[str, Any],
    customer_name: str,
    last_answer: str,
    wants_manager: bool,
    wants_end: bool,
) -> str:
    """Selects grounded fallback or escalation/closing message if needed."""
    sal = customer_name.split()[0] if customer_name else "ગ્રાહક"

    if raw_reply:
        return raw_reply

    if wants_manager:
        return f"બરાબર {salute(sal)}, હું તમને અમારા સિનિયર મેનેજર સાથે જોડું છું. કૃપા કરીને લાઇન પર રહેજો."

    if wants_end:
        return buildCallEndReply(customer_name)

    timeline = caseFollowUpReply(user_text, snap, customer_name)
    if timeline:
        return timeline
    grounded = groundedReplyForQuestion(user_text, snap, customer_name, last_answer)
    return grounded or fallbackConversationalReply(user_text, snap, customer_name)


_WHEN_PATTERN = re.compile(r"(?i)(ક્યારે|kyare|kyaare|\bwhen\b|કેટલા દિવસ|ketla divas|કેટલો સમય|ketlo samay|\bkab\b)")
_DOCS_PATTERN = re.compile(r"(?i)(દસ્તાવેજ|documents?|કાગળ|kagal|dastavej|પુરાવ|\bproof\b)")


def caseFollowUpReply(user_text: str, snap: dict[str, Any], customer_name: str) -> str | None:
    """
    "When will it be fixed?" and "which documents?" answered from the case data
    only. Used when the LLM gave no reply; returns None when the data has no answer.
    """
    sal = salute(customer_name.split()[0] if customer_name else "ગ્રાહક")
    issue = (snap.get("primaryIssue") or "").upper()
    t = (user_text or "").lower()
    if re.search(r"બ્રાન્ચ|branch", t) and re.search(r"ખુલ|સમય|khul|open|samay|time|timing", t):
        return f"{sal}, બ્રાન્ચના ચોક્કસ સમયની માહિતી મારી પાસે નથી. કૃપા કરીને તમારી નજીકની સહાયક બેંક બ્રાન્ચમાં પૂછી લેશો."
    asks_when = bool(_WHEN_PATTERN.search(user_text or ""))
    asks_docs = bool(_DOCS_PATTERN.search(user_text or ""))
    if not (asks_when or asks_docs):
        return None

    if "FREEZE" in issue:
        fz = snap.get("freezeDetails") or {}
        docs = gujaratiDocs(fz.get("requiredDocuments") or "")
        when = fz.get("resolutionTime") or ""
        return f"{sal}, {docs} સાથે નજીકની બ્રાન્ચમાં કેવાયસી ફોર્મ જમા કરાવો. {when} થઈ જશે.".replace(" .", ".")
    if "INOPERATIVE" in issue:
        ino = snap.get("inoperativeDetails") or {}
        how = ino.get("reactivationMethod") or "હોમ બ્રાન્ચમાં કેવાયસી ફોર્મ જમા કરાવો"
        return f"{sal}, {how}. એ પછી ખાતું ફરી ચાલુ થશે, અને તેનો કોઈ ચાર્જ નથી."
    if not asks_when:
        return None
    if "CHEQUE" in issue:
        chq = snap.get("cheque") or {}
        payee = gujaratiPart(chq.get("payeeName") or "") or "લાભાર્થી"
        return (
            f"{sal}, ચેક રિટર્ન થયો હોવાથી ₹{chq.get('amountInr', 0):,} તમારા ખાતામાંથી કપાયા નથી, "
            f"ફક્ત ₹{chq.get('chargesInr', 0):,} ચાર્જ લાગ્યો છે. "
            f"ખાતામાં રકમ જમા કરાવ્યા પછી તમે {payee}ને ફરીથી ચૂકવણી કરી શકો છો."
        )
    if "LIEN" in issue:
        usable = snap.get("availableBalanceInr") or 0
        return (
            f"{sal}, આ લિયન આવકવેરા વિભાગના આદેશથી લાગી છે, એટલે વિભાગ તેને છોડે ત્યારે જ હટશે. "
            f"તેની ચોક્કસ તારીખ બેંક પાસે નથી. ત્યાં સુધી તમે ₹{usable:,} વાપરી શકો છો."
        )
    if "HOLD" in issue:
        hd = snap.get("holdDetails") or {}
        eta = hd.get("resolutionEta") or "થોડા દિવસ"
        return f"{sal}, ₹{snap.get('holdAmountInr') or hd.get('holdAmount') or 0:,} ની રકમ સામાન્ય રીતે {eta}માં ક્લિયર થઈ જશે."
    return None


def handleConversation(state: CallState, db: Any = None) -> dict[str, Any]:
    """
    Main turn processing for ConversationNode.
    Decomposed into distinct stages: context prep, reasoning, intent reconciliation, memory.
    Routing is delegated to LangGraph conditional edges.
    """
    user_text = (state.get("lastUserText") or "").strip()

    # 1. Context Preparation
    payload, snap, customer_name, proof, last_answer = prepareConversationContext(state)

    # 1b. Turn guard: silence, a shared OTP, injection, "who are you?" and
    #     off-topic asks get a fixed reply. No LLM call, so it is also instant.
    guard_kind = classifyTurn(user_text)
    if guard_kind:
        reply = GUARD_REPLIES[guard_kind](customer_name)
        proof = updateCallMemory(proof, user_text, reply)
        proof["lastGuard"] = guard_kind
        return {
            "phase": "conversation",
            "speaker": "Sahayak",
            "lastAgentReply": reply,
            "handoffRequested": False,
            "callEnded": False,
            "proof": proof,
            "resolvedTopics": proof.get("resolvedTopics", []),
        }

    # 2. LLM Reasoning & Whitelisted Tool Execution
    agent_reply, llm_mgr, llm_end, proof = executeLlmReasoning(payload, snap, proof)

    # 3. Intent Detection & Reconciliation
    wants_manager, wants_end = detectCustomerIntents(user_text, llm_mgr, llm_end)

    # 4. Agent Reply Resolution
    final_reply = resolveAgentReply(
        agent_reply, user_text, snap, customer_name, last_answer, wants_manager, wants_end
    )

    # 5. Conversational Memory Update (tracks turns & resolved topics)
    proof = updateCallMemory(proof, user_text, final_reply)
    if wants_manager:
        proof["handoffRequested"] = True
    if wants_end:
        proof["callEnded"] = True

    # Determine phase corresponding to intent for node patch
    target_phase = "handoff_connecting" if wants_manager else ("end" if wants_end else "conversation")

    return {
        "phase": target_phase,
        "speaker": "Sahayak",
        "lastAgentReply": final_reply,
        "handoffRequested": wants_manager,
        "callEnded": wants_end,
        "proof": proof,
        "resolvedTopics": proof.get("resolvedTopics", []),
    }
