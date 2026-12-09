"""
End-to-end tests for the live WebSocket call loop (no API keys needed).

TTS is replaced with a fake that returns the sentence as "audio", so the tests
check what the customer would hear and in what order.
"""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from app.api import routes
from app.api import websocket as ws_module
from app.main import app
from app.ws import session as session_module


class FakeTts:
    def __init__(self, delay: float = 0.0) -> None:
        self.delay = delay
        self.spoken: list[str] = []

    def isConfigured(self) -> bool:
        return True

    def synthesize(self, text, speaker=None, language="gujarati"):
        time.sleep(self.delay)
        self.spoken.append(text)
        return (f"{speaker}:{text}", "audio/mpeg")


@pytest.fixture()
def client(monkeypatch):
    handler = ws_module.session_handler
    fake = FakeTts()
    monkeypatch.setattr(handler, "tts", fake)
    monkeypatch.setattr(session_module.settings, "enableTts", True)
    monkeypatch.setattr(session_module, "_warmed_up", True)
    session_module.CALL_STATES.clear()
    routes.SESSIONS.clear()
    with TestClient(app) as c:
        c.fake_tts = fake
        yield c


def start(client, account="ACC-CHQ-HARDIK") -> str:
    res = client.post("/api/sessions", json={"accountId": account})
    assert res.status_code == 200
    return res.json()["sessionId"]


def read_until(ws, kind, limit=40):
    seen = []
    for _ in range(limit):
        msg = ws.receive_json()
        seen.append(msg)
        if msg["type"] == kind:
            return msg, seen
    raise AssertionError(f"no {kind} in {[m['type'] for m in seen]}")


def test_unknown_account_is_rejected(client):
    assert client.post("/api/sessions", json={"accountId": "ACC-NOPE"}).status_code == 404


def test_unknown_session_gets_error_instead_of_a_random_customer(client):
    with client.websocket_connect("/ws/voice/does-not-exist") as ws:
        msg = ws.receive_json()
        assert msg["type"] == "error"


def test_greeting_streams_audio_and_hides_verification_answer(client):
    sid = start(client)
    with client.websocket_connect(f"/ws/voice/{sid}") as ws:
        state = ws.receive_json()
        assert state["type"] == "state" and state["phase"] == "consent"
        assert "expectedLast4" not in state["snapshot"]
        assert "mobile" not in state["snapshot"]
        end, seen = read_until(ws, "speech_end")
        audio = [m for m in seen if m["type"] == "audio"]
        assert audio and all(m["turnId"] == state["turnId"] for m in audio)
        assert [m["audioPart"] for m in audio] == list(range(1, len(audio) + 1))


def test_full_verified_call_and_rest_registry_stays_in_sync(client):
    sid = start(client)
    with client.websocket_connect(f"/ws/voice/{sid}") as ws:
        read_until(ws, "speech_end")
        ws.send_json({"type": "user", "text": "હા બોલો"})
        read_until(ws, "speech_end")
        # Natural sentence around the digits (used to fail verification).
        ws.send_json({"type": "user", "text": "મારા છેલ્લા ચાર આંકડા સાત બે નવ ચાર છે"})
        state, _ = read_until(ws, "state")
        while not state.get("verified"):
            state, _ = read_until(ws, "state")
        assert state["phase"] == "conversation"
        read_until(ws, "speech_end")

    call = client.get(f"/api/calls/{sid}").json()
    assert call["verified"] is True
    assert call["phase"] == "conversation"
    assert any(m["role"] == "user" for m in call["transcript"])


def test_reconnect_resumes_instead_of_greeting_again(client):
    sid = start(client)
    with client.websocket_connect(f"/ws/voice/{sid}") as ws:
        read_until(ws, "speech_end")
        ws.send_json({"type": "user", "text": "હા બોલો"})
        read_until(ws, "speech_end")
    spoken_before = len(client.fake_tts.spoken)

    with client.websocket_connect(f"/ws/voice/{sid}") as ws:
        state = ws.receive_json()
        assert state["phase"] == "verify"
        assert state["voice"]["ttsPending"] is False
        ws.send_json({"type": "ping"})
        assert ws.receive_json()["type"] == "pong"
    assert len(client.fake_tts.spoken) == spoken_before


def test_deterministic_turns_get_no_filler(client):
    sid = start(client)
    with client.websocket_connect(f"/ws/voice/{sid}") as ws:
        read_until(ws, "speech_end")
        ws.send_json({"type": "user", "text": "હા બોલો"})
        _, seen = read_until(ws, "speech_end")
        assert not any(m.get("isFiller") for m in seen)


def test_manager_handoff_speaks_with_manager_voice(client):
    sid = start(client)
    with client.websocket_connect(f"/ws/voice/{sid}") as ws:
        read_until(ws, "speech_end")
        ws.send_json({"type": "user", "text": "હા બોલો"})
        read_until(ws, "speech_end")
        ws.send_json({"type": "user", "text": "7294"})
        read_until(ws, "speech_end")
        ws.send_json({"type": "user", "text": "મને મેનેજર સાથે વાત કરાવો"})
        read_until(ws, "speech_end")  # Sahayak: "connecting you"
        state, seen = read_until(ws, "state")
        while state["callMode"] != "human":
            state, seen = read_until(ws, "state")
        _, seen = read_until(ws, "speech_end")
        audio = [m for m in seen if m["type"] == "audio"]
        assert audio and all(m["audioBase64"].startswith("ratan:") for m in audio)


def test_llm_tool_calls_execute_and_feed_a_second_reply(monkeypatch):
    from app.agent.nodes import conversation

    calls = []

    def fake_llm(system_prompt, user_payload, tools=None, **_):
        calls.append(user_payload)
        if len(calls) == 1:
            return {"tools_to_call": [{"name": "create_demo_service_request", "arguments": {"category": "Charge dispute"}}]}
        assert "TOOL_RESULTS" in user_payload
        ref = user_payload["TOOL_RESULTS"]["create_demo_service_request"]["caseRef"]
        return {"reply": f"તમારી ફરિયાદ {ref} નોંધાઈ ગઈ છે.", "wants_end": False}

    monkeypatch.setattr(conversation, "callLlmJson", fake_llm)
    from app.tools.banking import getAccountSnapshot

    snap = getAccountSnapshot("ACC-CHQ-HARDIK")
    payload = {"CUSTOMER_MESSAGE": "મારે ફરિયાદ નોંધાવવી છે"}
    reply, _, _, proof = conversation.executeLlmReasoning(payload, snap, {})
    assert proof["caseRef"].startswith("CAS-")
    assert proof["caseRef"] in reply
    assert len(calls) == 2


def test_recent_transactions_are_never_invented():
    from app.tools.banking import executeBankingTool, getAccountSnapshot

    res = executeBankingTool("list_recent_transactions", {}, getAccountSnapshot("ACC-INOP-SUNITA"))
    assert res["transactions"] == []


def test_end_call_endpoint_stops_the_live_call(client):
    sid = start(client)
    with client.websocket_connect(f"/ws/voice/{sid}") as ws:
        read_until(ws, "speech_end")
    assert client.post(f"/api/calls/{sid}/end").status_code == 200
    assert session_module.CALL_STATES[sid]["callEnded"] is True
    # Reconnecting to an ended call shows the final state and hangs up.
    with client.websocket_connect(f"/ws/voice/{sid}") as ws:
        assert ws.receive_json()["phase"] == "end"


def test_call_memory_is_bounded(monkeypatch):
    monkeypatch.setattr(session_module, "MAX_CALLS_IN_MEMORY", 3)
    session_module.CALL_STATES.clear()
    for i in range(5):
        session_module.CALL_STATES[f"s{i}"] = {"phase": "end" if i == 1 else "conversation"}
        session_module._pruneCallStates()
    assert len(session_module.CALL_STATES) == 3
    assert "s1" not in session_module.CALL_STATES  # finished calls go first


def test_llm_reply_streams_into_tts_before_the_model_finishes(client, monkeypatch):
    """The first sentence must be synthesised while the LLM is still writing."""
    from app.agent.nodes import conversation
    from app.llm.client import ReplySentenceStreamer, sentenceSink

    reply = "હાર્દિકભાઈ, ચાર્જ ₹523 અપૂરતા બેલેન્સને કારણે લાગ્યો છે. તમે ચેક ફરી જમા કરાવી શકો છો. બીજું કંઈ પૂછવું છે?"
    timeline: list[str] = []

    def fake_llm(system_prompt, user_payload, tools=None, **_):
        import json as _json
        raw = _json.dumps({"reply": reply, "wants_manager": False, "wants_end": False}, ensure_ascii=False)
        sink = sentenceSink.get() if not tools else None
        streamer = ReplySentenceStreamer(sink) if sink else None
        for i in range(0, len(raw), 8):
            if streamer:
                streamer.feed(raw[i:i + 8])
            time.sleep(0.01)  # the model is "typing"
        timeline.append("llm_done")
        return _json.loads(raw)

    monkeypatch.setattr(conversation, "callLlmJson", fake_llm)
    orig = client.fake_tts.synthesize

    def tracking_tts(text, speaker=None, language="gujarati"):
        timeline.append(f"tts:{text[:12]}")
        return orig(text, speaker, language)

    monkeypatch.setattr(client.fake_tts, "synthesize", tracking_tts)

    sid = start(client)
    with client.websocket_connect(f"/ws/voice/{sid}") as ws:
        read_until(ws, "speech_end")
        ws.send_json({"type": "user", "text": "હા, બોલો"})
        read_until(ws, "speech_end")
        ws.send_json({"type": "user", "text": "7294"})
        read_until(ws, "speech_end")
        timeline.clear()
        ws.send_json({"type": "user", "text": "આ ચાર્જ કેમ લાગ્યો?"})
        metrics, before = read_until(ws, "metrics")
        end, after = read_until(ws, "speech_end")
        seen = before + after

    assert metrics["streamed"] is True and metrics["firstSentenceMs"] is not None
    # Synthesis of sentence one started before the LLM call returned.
    first_tts = next(i for i, t in enumerate(timeline) if t.startswith("tts:હાર્દિક"))
    assert first_tts < timeline.index("llm_done")
    audio = [m for m in seen if m["type"] == "audio" and not m.get("isFiller")]
    spoken = " ".join(m["audioBase64"].split(":", 1)[1] for m in audio)
    assert spoken == reply  # every sentence once, in order


def test_public_scenarios_never_expose_verification_answers(client):
    for acc in client.get("/api/scenarios").json():
        assert "expectedLast4" not in acc and "mobile" not in acc and "cifId" not in acc


def test_supervisor_endpoints_require_token_when_configured(client, monkeypatch):
    monkeypatch.setattr(routes.settings, "supervisorToken", "s3cret")
    sid = start(client)
    assert client.get("/api/scenarios/supervisor").status_code == 401
    assert client.get(f"/api/calls/{sid}/supervisor").status_code == 401
    ok = client.get(f"/api/calls/{sid}/supervisor", headers={"X-Supervisor-Token": "s3cret"})
    assert ok.status_code == 200 and ok.json()["expectedLast4"] == "7294"
    assert client.get("/api/calls/nope/supervisor", headers={"X-Supervisor-Token": "s3cret"}).status_code == 404


def test_customer_is_addressed_in_gujarati_script(client):
    sid = start(client)
    with client.websocket_connect(f"/ws/voice/{sid}") as ws:
        state = ws.receive_json()
        greeting = state["messages"][-1]["content"]
    assert "હાર્દિકભાઈ" in greeting and "Hardik" not in greeting


def test_case_text_comes_from_snapshot_not_code():
    """Change the account data → every scripted reply changes with it."""
    from app.agent.case_rules import getCaseRules
    from app.prompts.explain import buildInitialExplanation
    from app.tools.banking import SEED_ACCOUNTS

    acc = {**SEED_ACCOUNTS[0]}
    acc["cheque"] = {**acc["cheque"], "chequeNumber": "111222", "amountInr": 30001, "chargesInr": 600}
    text = buildInitialExplanation(acc) + getCaseRules(acc, acc["customerName"])
    assert "111222" in text and "30,001" in text and "600" in text
    assert "847293" not in text and "49,847" not in text and "523" not in text
