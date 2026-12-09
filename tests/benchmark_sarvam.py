"""
Real Sarvam AI benchmark (needs SARVAM_API_KEY; no OpenAI key required).

Measures, for the agent's own Gujarati sentences:
  * Bulbul v3 TTS latency (cold, network) and AudioCache hit latency
  * Saaras v3 STT latency
  * Round-trip character error rate (CER): text → TTS → STT → compare.
    The audio is synthetic, so this is a pipeline sanity check, not the
    accuracy you would get from real callers on a phone line. Sentences with
    digits are reported apart: STT writes "₹49,847" back as Gujarati words,
    which is correct speech but scores as character errors.
  * Time to first audio for each full agent reply, with and without the
    quick-start split (a long first sentence is cut at its first comma).

Run from the repo root:
    cd backend && PYTHONPATH=. python ../tests/benchmark_sarvam.py
Results are written to tests/results/sarvam_benchmark.json.
"""

from __future__ import annotations

import base64
import json
import re
import statistics
import sys
import time
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from app.agent.graph import SahayakAgent  # noqa: E402
from app.config import settings  # noqa: E402
from app.tools.banking import SEED_ACCOUNTS  # noqa: E402
from app.voice.stt import SarvamSttClient  # noqa: E402
from app.voice.tts import SarvamTtsClient, audioCache, splitIntoSpokenSentences  # noqa: E402


def agent_replies() -> list[str]:
    """The replies the agent really says on the scripted path of each case."""
    agent = SahayakAgent()
    out: list[str] = []
    for acc in SEED_ACCOUNTS:
        state = {
            "sessionId": "bench", "accountId": acc["accountId"], "customerName": acc["customerName"],
            "caseType": acc["primaryIssue"], "phase": "connecting", "callMode": "ai", "verified": False,
            "messages": [], "snapshot": dict(acc), "accountFacts": dict(acc), "toolExecuted": {},
            "proof": {}, "consentRetries": 0, "verifyRetries": 0,
        }
        state = agent.initializeCall(state)
        for text in ["હા, બોલો", f"છેલ્લા ચાર આંકડા {acc['expectedLast4']} છે"]:
            state["lastUserText"] = text
            state["messages"] = [*state["messages"], {"role": "user", "content": text}]
            state = agent.processTurn(state)
        out.extend(m["content"] for m in state["messages"] if m["role"] == "assistant")
    return out


def agent_sentences(replies: list[str]) -> list[str]:
    out = [s for r in replies for s in splitIntoSpokenSentences(r, quick_start=False)]
    return list(dict.fromkeys(out))  # de-duplicate, keep order


def normalise(text: str) -> str:
    text = unicodedata.normalize("NFC", text)
    # Gujarati digits → ASCII so "૪" and "4" compare equal
    text = text.translate(str.maketrans("૦૧૨૩૪૫૬૭૮૯", "0123456789"))
    text = re.sub(r"[^\w]", "", text)  # spacing differences ("હાર્દિક ભાઈ") are not errors
    return text.lower()


def cer(ref: str, hyp: str) -> float:
    r, h = normalise(ref), normalise(hyp)
    if not r:
        return 0.0
    prev = list(range(len(h) + 1))
    for i, rc in enumerate(r, 1):
        cur = [i]
        for j, hc in enumerate(h, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (rc != hc)))
        prev = cur
    return prev[-1] / len(r)


def pct(values: list[float], p: float) -> float:
    s = sorted(values)
    k = max(0, min(len(s) - 1, round(p / 100 * (len(s) - 1))))
    return s[k]


def summary(values: list[float]) -> dict:
    return {
        "n": len(values),
        "p50": round(pct(values, 50), 1),
        "p90": round(pct(values, 90), 1),
        "min": round(min(values), 1),
        "max": round(max(values), 1),
    }


def main() -> None:
    if not settings.sarvamApiKey:
        sys.exit("SARVAM_API_KEY is not set")
    tts, stt = SarvamTtsClient(), SarvamSttClient()
    speaker = settings.sarvamSpeaker
    replies = agent_replies()
    sentences = agent_sentences(replies)
    print(f"{len(sentences)} unique agent sentences from {len(replies)} replies")

    tts_ms, cache_ms, stt_ms, cers, rows = [], [], [], [], []
    for s in sentences:
        t0 = time.perf_counter()
        res = tts.synthesize(s, speaker=speaker)
        t_tts = (time.perf_counter() - t0) * 1000
        if not res:
            print("  TTS failed:", s[:40]); continue
        tts_ms.append(t_tts)

        t0 = time.perf_counter()
        assert audioCache.get(s, speaker) or tts.synthesize(s, speaker=speaker)
        cache_ms.append((time.perf_counter() - t0) * 1000)

        audio = base64.b64decode(res[0])
        fmt = "wav" if audio[:4] == b"RIFF" else "mp3/other"
        t0 = time.perf_counter()
        heard = stt.transcribe(audio, "speech.wav" if fmt == "wav" else "speech.mp3", "gujarati")
        t_stt = (time.perf_counter() - t0) * 1000
        if not heard:
            print("  STT failed:", s[:40]); continue
        stt_ms.append(t_stt)
        e = cer(s, heard)
        if not re.search(r"\d", s):
            cers.append(e)
        rows.append({"text": s, "heard": heard, "cer": round(e, 3), "tts_ms": round(t_tts), "stt_ms": round(t_stt), "format": fmt})
        print(f"  tts {t_tts:6.0f} ms  stt {t_stt:6.0f} ms  cer {e:5.1%}  {s[:36]}")

    # Time to first audio: synthesis time of each reply's first clip (cache off).
    def first_clip_ms(reply: str, quick: bool) -> float:
        first = splitIntoSpokenSentences(reply, quick_start=quick)[0]
        audioCache.clear()
        t0 = time.perf_counter()
        tts.synthesize(first, speaker=speaker)
        return (time.perf_counter() - t0) * 1000

    long_replies = [r for r in dict.fromkeys(replies) if len(splitIntoSpokenSentences(r, quick_start=False)[0]) > 40]
    ttfa_plain = [first_clip_ms(r, False) for r in long_replies]
    ttfa_quick = [first_clip_ms(r, True) for r in long_replies]
    print(f"first audio, long replies: plain p50 {pct(ttfa_plain, 50):.0f} ms → quick start p50 {pct(ttfa_quick, 50):.0f} ms")

    result = {
        "measured_at": time.strftime("%Y-%m-%d %H:%M"),
        "tts_model": settings.sarvamModel, "stt_model": settings.sarvamSttModel, "speaker": speaker,
        "tts_ms": summary(tts_ms), "tts_cache_hit_ms": summary(cache_ms), "stt_ms": summary(stt_ms),
        "roundtrip_cer_no_digits": {
            "n": len(cers), "mean": round(statistics.mean(cers), 3),
            "p50": round(pct(cers, 50), 3), "max": round(max(cers), 3),
        },
        "first_audio_ms_long_replies": {"plain": summary(ttfa_plain), "quick_start": summary(ttfa_quick)},
        "samples": rows,
    }
    out = ROOT / "tests" / "results" / "sarvam_benchmark.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2))
    print(json.dumps({k: v for k, v in result.items() if k != "samples"}, indent=2))


if __name__ == "__main__":
    main()
