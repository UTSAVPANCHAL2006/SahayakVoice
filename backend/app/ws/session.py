"""
WebSocket session handler for Sahayak Voice.

One WebSocket = one live call. The handler keeps reading the socket while the
agent speaks, so the customer can barge in at any moment.

Latency techniques used here:
  T1  Adaptive filler: a short acknowledgment plays only if the LLM turn is
      still running after FILLER_DELAY_S. Instant deterministic turns
      (consent, verification) never get a filler in front of them.
  T2  LLM → TTS streaming: while the model is still writing its JSON answer,
      every finished sentence of "reply" goes straight to synthesis. Sentences
      synthesise concurrently and are sent in order, so the first audio leaves
      long before the model has finished.
  T3  AudioCache (see voice/tts.py) serves repeated phrases instantly.

Wire protocol (server → client):
  {"type": "state", turnId, phase, verified, callMode, messages, snapshot, proof, voice}
  {"type": "audio", turnId, audioBase64, audioMime, audioPart, audioParts, isFiller?}
  {"type": "speech_end", turnId}
  {"type": "metrics", turnId, agentMs, firstSentenceMs, streamed}
  {"type": "voice_warning", message}
  {"type": "error", message}
  {"type": "pong"}
Client → server:
  {"type": "user", text} | {"type": "audio", audioBase64} | {"type": "interrupt"} | {"type": "ping"}
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import re
import threading
import time
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

from app.agent.graph import SahayakAgent
from app.config import settings
from app.llm.client import sentenceSink
from app.observability.tracing import traceVoiceTurn
from app.tools.banking import getAccountSnapshot
from app.voice.language import getSpeakerName
from app.voice.stt import SarvamSttClient
from app.voice.tts import SarvamTtsClient, audioCache, splitIntoSpokenSentences
from app.agent.turn_guard import maskSecrets

log = logging.getLogger("sahayak.voice")

# Gender-neutral fillers: the default AI voice is female, so masculine forms
# such as "સમજ્યો" would sound wrong.
FILLER_PHRASES = [
    "જી, એક ક્ષણ.",
    "જી, ચોક્કસ, હું જોઉં છું.",
    "હા, બિલકુલ, એક સેકન્ડ.",
    "જી, હું તમારી વિગત જોઉં છું.",
    "એક ક્ષણ, હું ચેક કરું છું.",
    "જી, હા, એક ક્ષણ.",
]

# Only turns that go through the LLM are slow enough to need a filler.
LLM_PHASES = {"explain", "conversation"}
# Phases whose LLM reply is spoken as-is, so it can be streamed into TTS.
STREAMABLE_PHASES = LLM_PHASES | {"handoff"}
FILLER_DELAY_S = 0.45

# Fields the customer-facing client must never receive (the verification
# answer and raw identifiers). The supervisor endpoint serves them separately.
PRIVATE_SNAPSHOT_FIELDS = {"expectedLast4", "mobile", "cifId"}

# Live call state per session id, so a dropped socket resumes the same call
# instead of greeting the customer again.
CALL_STATES: dict[str, dict[str, Any]] = {}
MAX_CALLS_IN_MEMORY = 500


def endCallState(session_id: str) -> None:
    """Marks a live call as ended (e.g. the operator pressed End call)."""
    state = CALL_STATES.get(session_id)
    if state is not None:
        state["callEnded"] = True
        state["phase"] = "end"
        state["callMode"] = "ended"


def _pruneCallStates() -> None:
    """Bounded memory: drop the oldest finished calls first, then the oldest calls."""
    overflow = len(CALL_STATES) - MAX_CALLS_IN_MEMORY
    if overflow <= 0:
        return
    ended = [sid for sid, st in CALL_STATES.items() if st.get("callEnded") or st.get("phase") == "end"]
    victims = (ended + [sid for sid in CALL_STATES if sid not in ended])[:overflow]
    for sid in victims:
        CALL_STATES.pop(sid, None)

_warmup_lock = threading.Lock()
_warmed_up = False


def _warmupFillerCache(tts: SarvamTtsClient) -> None:
    """Pre-renders the fillers once per process so they play from cache."""
    global _warmed_up
    with _warmup_lock:
        if _warmed_up or not tts.isConfigured():
            return
        _warmed_up = True
    speaker = getSpeakerName("ai")
    for phrase in FILLER_PHRASES:
        if not audioCache.get(phrase, speaker):
            tts.synthesize(phrase, speaker=speaker)


def publicSnapshot(snapshot: dict[str, Any] | None) -> dict[str, Any] | None:
    if not snapshot:
        return snapshot
    return {k: v for k, v in snapshot.items() if k not in PRIVATE_SNAPSHOT_FIELDS}


class CallConnection:
    """Per-socket send state: one lock, one turn counter, one speech task."""

    def __init__(self, websocket: WebSocket) -> None:
        self.ws = websocket
        self.lock = asyncio.Lock()
        self.turn = 0
        self.speech: asyncio.Task | None = None
        self.fillerIndex = 0
        self.warnedVoice = False

    async def send(self, payload: dict[str, Any]) -> None:
        async with self.lock:
            await self.ws.send_json(payload)

    async def stopSpeaking(self) -> None:
        task, self.speech = self.speech, None
        if task and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass


class VoiceSessionHandler:
    def __init__(self) -> None:
        self.agent = SahayakAgent()
        self.tts = SarvamTtsClient()
        self.stt = SarvamSttClient()

    # ── Call lifecycle ────────────────────────────────────────────────────────

    def _newCallState(self, session_id: str, account_id: str, db: Any) -> dict[str, Any]:
        snapshot = getAccountSnapshot(account_id, db)
        state: dict[str, Any] = {
            "sessionId": session_id,
            "accountId": snapshot.get("accountId", account_id),
            "customerName": snapshot.get("customerName", "ગ્રાહક"),
            "caseType": snapshot.get("primaryIssue", ""),
            "phase": "connecting",
            "callMode": "ai",
            "verified": False,
            "messages": [],
            "lastUserText": "",
            "lastAgentReply": "",
            "snapshot": snapshot,
            "accountFacts": snapshot,
            "toolExecuted": {},
            "proof": {"callLang": "gujarati"},
            "consentRetries": 0,
            "verifyRetries": 0,
        }
        return self.agent.initializeCall(state, db)

    @staticmethod
    def _isEnded(state: dict[str, Any]) -> bool:
        return bool(state.get("callEnded") or state.get("phase") == "end")

    def _remember(self, session_id: str, state: dict[str, Any]) -> None:
        CALL_STATES[session_id] = state
        _pruneCallStates()
        # Mirror into the REST registry so /api/calls/{id} reflects the live call.
        from app.api.routes import SESSIONS

        sess = SESSIONS.get(session_id)
        if sess is not None:
            sess.update(
                phase=state.get("phase"),
                verified=bool(state.get("verified")),
                messages=list(state.get("messages") or []),
                proof=state.get("proof") or {},
                callEnded=self._isEnded(state),
            )

    async def handle(
        self,
        websocket: WebSocket,
        db: Any,
        session_id: str,
        account_id: str,
    ) -> None:
        await websocket.accept()
        conn = CallConnection(websocket)
        asyncio.create_task(asyncio.to_thread(_warmupFillerCache, self.tts))

        try:
            state = CALL_STATES.get(session_id)
            if state is None:
                state = await asyncio.to_thread(self._newCallState, session_id, account_id, db)
                self._remember(session_id, state)
                conn.turn += 1
                await self._emit(conn, state, state.get("lastAgentReply"))
                conn.speech = asyncio.create_task(self._speak(conn, state, state.pop("lastAgentReply", "")))
            else:
                # Reconnect: show where the call is, do not greet again.
                await self._emit(conn, state, None)

            while not self._isEnded(state):
                payload = await self._receive(websocket)
                if payload is None:
                    continue
                kind = payload.get("type")

                if kind == "ping":
                    await conn.send({"type": "pong"})
                    continue
                if kind == "interrupt":
                    await conn.stopSpeaking()
                    continue

                user_text = await self._userText(conn, payload)
                if not user_text:
                    continue
                # Hide an OTP / PIN / card number before it is stored, shown or sent anywhere.
                user_text, _ = maskSecrets(user_text)

                # Barge-in: the customer spoke, so the old reply stops now.
                await conn.stopSpeaking()
                conn.turn += 1
                state["lastUserText"] = user_text
                state["messages"] = [
                    *(state.get("messages") or []),
                    {"role": "user", "speaker": "Customer", "content": user_text},
                ]
                await self._emit(conn, state, None)

                try:
                    replies, state, first_speech = await self._runTurn(conn, state, db)
                except Exception:
                    log.exception("agent turn failed (session=%s)", session_id)
                    await conn.send({
                        "type": "error",
                        "message": "Agent could not process that turn. Please repeat.",
                    })
                    continue

                self._remember(session_id, state)
                conn.speech = asyncio.create_task(self._deliver(conn, replies, first_speech))

            # Let the closing line finish before hanging up.
            if conn.speech:
                await asyncio.wait({conn.speech}, timeout=30)

        except WebSocketDisconnect:
            log.info("customer disconnected (session=%s)", session_id)
        except Exception:
            log.exception("voice session crashed (session=%s)", session_id)
            try:
                await conn.send({"type": "error", "message": "Call dropped because of a server error."})
            except Exception:
                pass
        finally:
            await conn.stopSpeaking()
            try:
                await websocket.close()
            except Exception:
                pass

    async def _receive(self, websocket: WebSocket) -> dict[str, Any] | None:
        raw = await websocket.receive_text()
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            return None
        return payload if isinstance(payload, dict) else None

    async def _userText(self, conn: CallConnection, payload: dict[str, Any]) -> str:
        kind = payload.get("type")
        if kind == "user":
            return str(payload.get("text") or "").strip()[:600]
        if kind == "audio":
            b64 = payload.get("audioBase64") or payload.get("audio")
            if not b64:
                return ""
            try:
                audio = base64.b64decode(b64, validate=True)
            except (binascii.Error, ValueError):
                return ""
            # STT is a blocking HTTP call: keep it off the event loop.
            text = await asyncio.to_thread(self.stt.transcribe, audio, "input.webm", "gujarati")
            if not text:
                await conn.send({"type": "error", "message": "Could not hear that clearly. Please repeat."})
            return text.strip()
        return ""

    # ── Turn execution ───────────────────────────────────────────────────────

    async def _runTurn(
        self, conn: CallConnection, state: dict[str, Any], db: Any
    ) -> tuple[list[tuple[dict[str, Any], str]], dict[str, Any], asyncio.Task | None]:
        """
        Runs one customer turn. Returns the replies, the new state and, when the
        first reply was streamed, the speech task that is already speaking it.
        """
        loop = asyncio.get_running_loop()
        phase = state.get("phase")
        needs_filler = state.get("callMode", "ai") == "ai" and phase in LLM_PHASES
        streaming = self._canSpeak() and phase in STREAMABLE_PHASES

        sentences: asyncio.Queue[str | None] = asyncio.Queue()
        streamed: list[str] = []
        first_sentence = asyncio.Event()
        t0 = time.perf_counter()
        first_ms: list[float] = []

        def sink(sentence: str) -> None:  # runs on the agent's worker thread
            def push() -> None:
                if not first_ms:
                    first_ms.append((time.perf_counter() - t0) * 1000)
                streamed.append(sentence)
                sentences.put_nowait(sentence)
                first_sentence.set()
            loop.call_soon_threadsafe(push)

        def run() -> dict[str, Any]:
            token = sentenceSink.set(sink if streaming else None)
            try:
                return self.agent.processTurn(state, db)
            finally:
                sentenceSink.reset(token)

        speech = (
            asyncio.create_task(self._speakQueue(conn, self._speakerFor(state), sentences, end=False))
            if streaming else None
        )
        try:
            with traceVoiceTurn(str(state.get("sessionId", "")), name="voice_turn",
                                metadata={"phase": phase, "callMode": state.get("callMode")}) as trace:
                task = asyncio.create_task(asyncio.to_thread(run))
                if needs_filler:
                    waiter = asyncio.create_task(first_sentence.wait())
                    done, _ = await asyncio.wait(
                        {task, waiter}, timeout=FILLER_DELAY_S, return_when=asyncio.FIRST_COMPLETED
                    )
                    waiter.cancel()
                    if not done:
                        await self._sendFiller(conn)
                state = await task
                agent_ms = (time.perf_counter() - t0) * 1000
                trace["output"] = {
                    "agentMs": round(agent_ms, 1),
                    "firstSentenceMs": round(first_ms[0], 1) if first_ms else None,
                    "streamedSentences": len(streamed),
                    "phaseAfter": state.get("phase"),
                }
        except BaseException:
            if speech:
                speech.cancel()
            raise

        reply = state.pop("lastAgentReply", "") or ""
        if speech:
            for sentence in self._unspokenSentences(reply, streamed):
                sentences.put_nowait(sentence)
            sentences.put_nowait(None)

        log.info("turn %s: agent %.0f ms, first sentence %s, streamed %d",
                 conn.turn, agent_ms, f"{first_ms[0]:.0f} ms" if first_ms else "-", len(streamed))
        await conn.send({
            "type": "metrics",
            "turnId": conn.turn,
            "agentMs": round(agent_ms),
            "firstSentenceMs": round(first_ms[0]) if first_ms else None,
            "streamed": bool(streamed),
        })

        replies = [(dict(state), reply)]
        if state.get("phase") == "handoff_connecting":
            # Sahayak says it is transferring; the manager then speaks first.
            state = await asyncio.to_thread(self.agent.processTurn, state, db)
            replies.append((dict(state), state.pop("lastAgentReply", "") or ""))
        return replies, state, speech

    @staticmethod
    def _unspokenSentences(reply: str, streamed: list[str]) -> list[str]:
        """What is left to say once the streamed sentences have been spoken."""
        if not streamed:
            return splitIntoSpokenSentences(reply)
        collapse = lambda t: re.sub(r"\s+", " ", t).strip()  # noqa: E731
        full, said = collapse(reply), collapse(" ".join(streamed))
        if full.startswith(said):
            # Audio is already playing, so no need to shorten the next clip.
            return splitIntoSpokenSentences(full[len(said):], quick_start=False)
        # The final reply differs from what streamed (should not happen: the
        # streamed call's reply is used verbatim). Do not repeat ourselves.
        log.warning("streamed speech differs from final reply; skipping the rest")
        return []

    async def _deliver(
        self,
        conn: CallConnection,
        replies: list[tuple[dict[str, Any], str]],
        first_speech: asyncio.Task | None = None,
    ) -> None:
        try:
            for idx, (snap_state, text) in enumerate(replies):
                await self._emit(conn, snap_state, text)
                if idx == 0 and first_speech is not None:
                    # Audio may already be playing; speech_end must follow the text.
                    await first_speech
                    await conn.send({"type": "speech_end", "turnId": conn.turn})
                else:
                    await self._speak(conn, snap_state, text)
        finally:
            if first_speech is not None and not first_speech.done():
                first_speech.cancel()

    # ── Output ───────────────────────────────────────────────────────────────

    def _speakerFor(self, state: dict[str, Any]) -> str:
        return getSpeakerName(state.get("callMode", "ai"), state.get("speaker"))

    def _canSpeak(self) -> bool:
        return bool(settings.enableTts and self.tts.isConfigured())

    async def _emit(self, conn: CallConnection, state: dict[str, Any], speak_text: str | None) -> None:
        """Sends the call state. Text is visible at once; audio follows."""
        call_mode = state.get("callMode", "ai")
        proof = state.get("proof") or {}
        await conn.send({
            "type": "state",
            "turnId": conn.turn,
            "phase": state.get("phase"),
            "verified": bool(state.get("verified")),
            "callMode": call_mode,
            "snapshot": publicSnapshot(state.get("snapshot")),
            "proof": proof,
            "messages": state.get("messages", []),
            "caseRef": proof.get("caseRef"),
            "audioBase64": None,
            "audioMime": "audio/wav",
            "voice": {
                "speaker": self._speakerFor(state),
                "gender": "male" if call_mode == "human" else settings.agentGender,
                "tts": self.tts.isConfigured(),
                "llm": bool(settings.openaiApiKey),
                "langfuse": settings.langfuseEnabled,
                "callLang": "gujarati",
                "ttsPending": bool(speak_text and self._canSpeak()),
                "cacheStats": audioCache.stats(),
            },
        })

    async def _sendFiller(self, conn: CallConnection) -> None:
        if not self._canSpeak():
            return
        phrase = FILLER_PHRASES[conn.fillerIndex % len(FILLER_PHRASES)]
        conn.fillerIndex += 1
        res = await asyncio.to_thread(self.tts.synthesize, phrase, getSpeakerName("ai"))
        if res:
            await conn.send({
                "type": "audio",
                "turnId": conn.turn,
                "audioBase64": res[0],
                "audioMime": res[1],
                "audioPart": 0,
                "audioParts": 0,
                "isFiller": True,
                "pauseAfterMs": 0,
            })

    async def _speak(self, conn: CallConnection, state: dict[str, Any], text: str) -> None:
        """Speaks a complete reply, sentence by sentence."""
        queue: asyncio.Queue[str | None] = asyncio.Queue()
        for sentence in (splitIntoSpokenSentences(text) if text and self._canSpeak() else []):
            queue.put_nowait(sentence)
        queue.put_nowait(None)
        await self._speakQueue(conn, self._speakerFor(state), queue)

    async def _speakQueue(
        self,
        conn: CallConnection,
        speaker: str,
        sentences: asyncio.Queue[str | None],
        end: bool = True,
    ) -> None:
        """
        Synthesises sentences as they arrive (None ends the reply). Synthesis runs
        concurrently; audio is sent strictly in order.
        """
        turn = conn.turn
        jobs: asyncio.Queue[asyncio.Task | None] = asyncio.Queue()
        started: list[asyncio.Task] = []

        async def produce() -> None:
            while True:
                sentence = await sentences.get()
                if sentence is None:
                    await jobs.put(None)
                    return
                job = asyncio.create_task(asyncio.to_thread(self.tts.synthesize, sentence, speaker))
                started.append(job)
                await jobs.put(job)

        producer = asyncio.create_task(produce())
        total = sent = 0
        try:
            while True:
                job = await jobs.get()
                if job is None:
                    break
                total += 1
                res = await job
                if not res:
                    continue
                sent += 1
                await conn.send({
                    "type": "audio",
                    "turnId": turn,
                    "audioBase64": res[0],
                    "audioMime": res[1],
                    "audioPart": total,
                    "audioParts": 0,  # unknown while streaming
                    "pauseAfterMs": 120,
                })
            if total and not sent and not conn.warnedVoice:
                conn.warnedVoice = True
                await conn.send({
                    "type": "voice_warning",
                    "message": "Voice synthesis is unavailable right now. The call continues as text.",
                })
        finally:
            producer.cancel()
            for job in started:
                job.cancel()
        if end:
            await conn.send({"type": "speech_end", "turnId": turn})
