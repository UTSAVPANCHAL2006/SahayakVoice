"""
LLM Client for Sahayak Voice.
Uses OpenAI gpt-4o-mini with streaming JSON mode and tool calling.
Includes automatic IPv4 socket resolution (bypasses macOS 9s IPv6 blackhole on Indian ISPs).
All callers use the same callLlmJson / callLlmText interface.
"""

from __future__ import annotations

import contextvars
import json
import logging
import re
import socket
import time
from typing import Any, Callable
from app.config import settings

# ──────────────────────────────────────────────────────────────────────────────
# Optional: force IPv4 resolution (FORCE_IPV4). Prevents a ~9 s TCP hang on
# networks where a broken IPv6 route is tried before IPv4.
# ──────────────────────────────────────────────────────────────────────────────
_orig_getaddrinfo = socket.getaddrinfo


def _getaddrinfo_ipv4(host: Any, port: Any, family: int = 0, type: int = 0, proto: int = 0, flags: int = 0) -> Any:
    return _orig_getaddrinfo(host, port, socket.AF_INET, type, proto, flags)


if settings.forceIpv4:
    socket.getaddrinfo = _getaddrinfo_ipv4

try:
    from openai import OpenAI
except ImportError:
    OpenAI = None  # type: ignore


# ──────────────────────────────────────────────────────────────────────────────
# Client singleton (lazy-init, connection-pooled)
# ──────────────────────────────────────────────────────────────────────────────

_openai_client = None
log = logging.getLogger("sahayak.llm")

# The voice session installs a sentence sink for the duration of one turn.
# Every tool-free JSON call made during that turn then streams the sentences of
# its "reply" field to the sink the moment each one is complete, so speech
# synthesis starts while the model is still writing the rest of the answer.
sentenceSink: contextvars.ContextVar[Callable[[str], None] | None] = contextvars.ContextVar(
    "sentenceSink", default=None
)

_SENTENCE_END = ".!?।"


class ReplySentenceStreamer:
    """
    Incrementally decodes the JSON string value of "reply" from a streamed JSON
    object and emits each complete sentence exactly once.

    A sentence ends at . ! ? or । followed by whitespace (so ₹1.5 or 2.0 never
    split), or at the closing quote of the string. The very first piece may
    also end at a comma, so the first audio clip is short and starts sooner.
    """

    _KEY = re.compile(r'"reply"\s*:\s*"')

    def __init__(self, emit: Callable[[str], None]) -> None:
        self.emit = emit
        self.raw = ""
        self.start: int | None = None  # index in raw just after the opening quote
        self.pos = 0                   # next raw index to decode
        self.decoded = ""
        self.emitted_upto = 0          # index into decoded already emitted
        self.closed = False
        self.emitted: list[str] = []

    def feed(self, chunk: str) -> None:
        if self.closed:
            return
        self.raw += chunk
        if self.start is None:
            m = self._KEY.search(self.raw)
            if not m:
                return
            self.start = self.pos = m.end()
        self._decode()
        self._flush(final=self.closed)

    def _decode(self) -> None:
        raw, i = self.raw, self.pos
        out: list[str] = []
        while i < len(raw):
            ch = raw[i]
            if ch == '"':
                self.closed = True
                i += 1
                break
            if ch == "\\":
                if i + 1 >= len(raw):
                    break  # wait for the rest of the escape
                nxt = raw[i + 1]
                if nxt == "u":
                    if i + 6 > len(raw):
                        break
                    try:
                        out.append(chr(int(raw[i + 2:i + 6], 16)))
                    except ValueError:
                        pass
                    i += 6
                    continue
                out.append({"n": " ", "t": " ", "r": " "}.get(nxt, nxt))
                i += 2
                continue
            out.append(ch)
            i += 1
        self.pos = i
        self.decoded += "".join(out)

    def _flush(self, final: bool) -> None:
        text = self.decoded
        cut = self.emitted_upto
        for idx in range(self.emitted_upto, len(text)):
            boundary = text[idx] in _SENTENCE_END or (not self.emitted and text[idx] == ",")
            if boundary and idx + 1 < len(text) and text[idx + 1].isspace():
                piece = text[cut:idx + 1].strip()
                # Very short fragments ("જી.") ride along with the next sentence.
                min_len = 12 if text[idx] == "," else 15
                if len(piece) >= min_len:
                    self._send(piece)
                    cut = idx + 1
        if final and text[cut:].strip():
            self._send(text[cut:].strip())
            cut = len(text)
        self.emitted_upto = cut

    def _send(self, sentence: str) -> None:
        self.emitted.append(sentence)
        try:
            self.emit(sentence)
        except Exception:
            log.exception("sentence sink failed")


def _getOpenAiClient() -> Any:
    """Returns cached OpenAI client with persistent connection pool."""
    global _openai_client
    if _openai_client is not None:
        return _openai_client
    if OpenAI and settings.openaiApiKey:
        _openai_client = OpenAI(
            api_key=settings.openaiApiKey,
            max_retries=2,
            timeout=15.0,
        )
        return _openai_client
    return None


# ──────────────────────────────────────────────────────────────────────────────
# Public API
# ──────────────────────────────────────────────────────────────────────────────


def callLlmJson(
    system_prompt: str,
    user_payload: dict[str, Any],
    tools: list[dict] | None = None,
    temperature: float = 0.3,
    on_sentence: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """
    Calls OpenAI LLM with streaming JSON mode and returns structured dict.
    Streaming cuts Time-To-First-Token (TTFT) from 10s down to <1s.
    Optional on_sentence callback receives spoken Gujarati sentences as they stream.
    Returns: {"reply": "...", "tools_to_call": [...], "wants_manager": bool, "wants_end": bool}
    """
    t_start = time.perf_counter()
    user_text = json.dumps(user_payload, ensure_ascii=False)
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_text},
    ]

    openai_client = _getOpenAiClient()
    if not openai_client:
        return {}

    try:
        kwargs: dict[str, Any] = {
            "model": settings.openaiModel,
            "messages": messages,
            "temperature": temperature,
            "response_format": {"type": "json_object"},
            "max_tokens": 180,
            "stream": True,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"

        stream = openai_client.chat.completions.create(**kwargs)

        content_parts: list[str] = []
        tools_dict: dict[int, dict[str, str]] = {}
        ttft_ms: float | None = None

        # Sentence streaming: only for tool-free calls, whose reply is final.
        sink = on_sentence or (sentenceSink.get() if not tools else None)
        streamer = ReplySentenceStreamer(sink) if sink else None

        for chunk in stream:
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta

            if delta.content:
                if ttft_ms is None:
                    ttft_ms = (time.perf_counter() - t_start) * 1000
                content_parts.append(delta.content)
                if streamer:
                    streamer.feed(delta.content)

            if delta.tool_calls:
                for tc in delta.tool_calls:
                    idx = tc.index
                    if idx not in tools_dict:
                        tools_dict[idx] = {
                            "name": tc.function.name if tc.function and tc.function.name else "",
                            "arguments": tc.function.arguments if tc.function and tc.function.arguments else "",
                        }
                    else:
                        if tc.function and tc.function.name:
                            tools_dict[idx]["name"] += tc.function.name
                        if tc.function and tc.function.arguments:
                            tools_dict[idx]["arguments"] += tc.function.arguments

        full_content = "".join(content_parts).strip()
        parsed: dict[str, Any] = {}
        if full_content:
            try:
                parsed = json.loads(full_content)
            except Exception:
                # If json has trailing text, attempt clean extraction
                m = re.search(r"\{.*\}", full_content, re.DOTALL)
                if m:
                    parsed = json.loads(m.group(0))

        # Reassemble streamed tool calls if present
        tools_to_call: list[dict[str, Any]] = []
        for idx in sorted(tools_dict.keys()):
            item = tools_dict[idx]
            try:
                args = json.loads(item.get("arguments") or "{}")
            except Exception:
                args = {}
            tools_to_call.append({
                "name": item.get("name", ""),
                "arguments": args,
            })

        if tools_to_call:
            parsed["tools_to_call"] = tools_to_call

        llm_ms = (time.perf_counter() - t_start) * 1000
        _logLlmCall(
            "openai",
            settings.openaiModel,
            messages,
            parsed,
            llm_ms,
            user_payload,
            ttft_ms=ttft_ms or llm_ms,
        )
        return parsed

    except Exception as exc:
        # Callers fall back to grounded deterministic replies on {}.
        log.warning("LLM JSON call failed: %s", exc)
        return {}


def callLlmText(
    system_prompt: str,
    user_message: str,
    temperature: float = 0.4,
) -> str:
    """
    Plain-text LLM completion using OpenAI streaming.
    """
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_message},
    ]

    openai_client = _getOpenAiClient()
    if not openai_client:
        return ""

    try:
        stream = openai_client.chat.completions.create(
            model=settings.openaiModel,
            messages=messages,
            temperature=temperature,
            max_tokens=250,
            stream=True,
        )
        parts = []
        for chunk in stream:
            if chunk.choices and chunk.choices[0].delta.content:
                parts.append(chunk.choices[0].delta.content)
        return "".join(parts).strip()
    except Exception as exc:
        log.warning("LLM text call failed: %s", exc)
        return ""


# ──────────────────────────────────────────────────────────────────────────────
# Internal: Langfuse instrumentation
# ──────────────────────────────────────────────────────────────────────────────

def _logLlmCall(
    provider: str,
    model: str,
    messages: list,
    output: dict,
    latency_ms: float,
    user_payload: dict,
    ttft_ms: float | None = None,
) -> None:
    """Fire-and-forget Langfuse logging with latency and TTFT metrics."""
    try:
        from app.observability.tracing import isEnabled, logLlmGeneration
        if isEnabled():
            meta: dict[str, Any] = {
                "total_latency_ms": round(latency_ms, 1),
            }
            if ttft_ms is not None:
                meta["ttft_ms"] = round(ttft_ms, 1)

            logLlmGeneration(
                session_id=str(user_payload.get("CUSTOMER_NAME", "session")),
                name=f"llm_{provider}_streaming",
                model=f"{provider}/{model}",
                input_messages=messages,
                output_response={**output, "_metrics": meta},
                metadata=meta,
            )
    except Exception:
        pass
