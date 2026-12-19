# Sahayak Voice

An outbound voice agent for retail banking that speaks **Gujarati**. It calls a customer
about a problem on their account, asks whether they can talk, verifies them with the last
4 digits of the account, explains the issue from the bank's records and answers follow-up
questions. If the customer asks for a person, a senior manager persona takes over the same
call in a different voice.

## What a call looks like

```mermaid
flowchart LR
    G[Greet] --> C{Consent}
    C -- busy / driving --> E[End]
    C -- yes --> V{Verify last 4}
    V -- wrong, < 3 tries --> V
    V -- 3 wrong --> E
    V -- match --> F[Fetch snapshot] --> X[Explain]
    X --> T[Conversation · LLM]
    T -- follow-up --> T
    T -- "manager" --> H[Handoff · manager voice]
    H --> H
    T -- goodbye --> E
    H -- goodbye --> E
```

### How one turn runs

The diagram above is the whole call, which spans many turns. A phone call waits
for the customer after every reply, so each turn is one `workflow.invoke(...)`
of the compiled `StateGraph(CallState)`:

```mermaid
flowchart LR
    S([START]) -->|phase router| N{routeByPhase}
    N -->|consent| C[ConsentNode] --> E([END])
    N -->|verify| V[VerifyNode]
    V -->|verified| F[FetchNode] --> X[ExplainNode] --> E
    V -->|wrong / 3 failures| E
    N -->|conversation| T[ConversationNode] --> E
    N -->|handoff_connecting| M[ManagerJoinNode] --> E
    N -->|handoff / human| H[HandoffNode] --> E
    N -->|end| D[EndNode] --> E
```

Nodes decide where the call goes next by setting `phase`; the router reads it on
the next turn. `SahayakAgent.processTurn` only calls the graph, so the routing
lives in one place. `backend/tests/test_graph_runtime.py` checks that every turn
is a graph invoke.

Everything except **Conversation** and the manager's replies is deterministic: consent,
verification and the first explanation are templates over the account snapshot, so they are
instant and cannot hallucinate. The LLM only handles the open conversation, and when it is
unavailable the agent falls back to grounded replies built from the same case rules.

## Five seeded cases

| Account | Customer | Case | Key facts |
| --- | --- | --- | --- |
| `ACC-CHQ-HARDIK` | Hardik Patel | Cheque bounce | Cheque #847293, ₹49,847, ₹523 return charge |
| `ACC-LIEN-PRIYA` | Pratik Sharma | Lien | ₹38,419 under IT-ATTACH-2026-8891, ₹14,364 usable |
| `ACC-HOLD-AMIT` | Amit Singh | UPI hold | ₹19,847 on hold, ₹77,494 available, 2 working days |
| `ACC-FREEZE-VIKRAM` | Vikram Mehta | Debit freeze | Re-KYC pending, ₹78,329 safe, credits allowed |
| `ACC-INOP-SUNITA` | Sunil Rao | Inoperative | No activity since 14 Aug 2024, free reactivation |

Data lives in [`backend/app/tools/banking.py`](backend/app/tools/banking.py). Prompts and
case rules read these values at runtime.

## Voice pipeline

| Stage | Engine |
| --- | --- |
| Speech to text | Sarvam **Saaras v3** (`gu-IN`) |
| Agent | LangGraph `StateGraph`, one `invoke` per customer turn ([`agent/graph.py`](backend/app/agent/graph.py)) |
| LLM | OpenAI **gpt-4o-mini**, streaming JSON mode; tools only when the customer asks for an action |
| Text to speech | Sarvam **Bulbul v3**: `kavya` for the agent, `ratan` for the manager, 22.05 kHz WAV |

Latency and turn-taking ([`ws/session.py`](backend/app/ws/session.py)):

- **Adaptive filler**: a short cached acknowledgement plays only if an LLM turn is still
  running after 450 ms. Deterministic turns never get one.
- **LLM → TTS streaming**: while the model is still writing its JSON answer, each finished
  sentence of `reply` goes straight to synthesis (`ReplySentenceStreamer` in `llm/client.py`).
  Sentences synthesise concurrently and are sent in order, so the first audio leaves before the
  model has finished. Every turn emits a `metrics` event (agent ms, first-sentence ms) that the
  console shows.
- **Native names**: customers are addressed in Gujarati script with the right honorific
  (`agent/names.py`), e.g. "હાર્દિકભાઈ", never a Latin name inside Gujarati speech.
- **Quick start**: synthesis time grows with text length, and the customer only waits for
  the first clip. A long first sentence is cut at its first comma, so the first audio is ready
  sooner while the rest synthesises behind it.
- **Audio cache**: thread-safe LRU of 128 clips for greetings, prompts and fillers.
- **Barge-in**: the socket keeps reading while the agent speaks; new speech or an
  `interrupt` message cancels the reply. Every audio chunk carries a `turnId` so the browser
  drops stale audio.
- **Resume**: a dropped socket rejoins the same call state instead of greeting again.
- **Hands-free turns**: energy-based voice activity detection in the browser ends the
  customer's turn after ~1.1 s of silence, so nobody has to tap the mic twice.
- **Bounded memory**: at most 500 live call states are kept; finished calls are evicted first.

## Safety

- No balance or case detail before verification succeeds.
- The expected last 4 digits and the mobile number are never sent to the browser.
- One utterance with digits is one verification attempt (at most 2 candidate numbers are read
  from it). A turn without digits ("I forgot", "who is this?", "tell me my balance") gets a
  helpful answer and keeps the attempts, up to 3 times, so nobody can stall the call.
- **Turn guard** (`backend/app/agent/turn_guard.py`), regex only, before any node or LLM call:
  - an OTP / PIN / CVV said aloud is masked to `[છુપાવેલ]` the moment the text arrives, so it
    never reaches the transcript, call memory, the LLM or Langfuse; long card or Aadhaar
    numbers keep only their last 4;
  - silence, a shared secret, prompt injection, "who are you?" and clear off-topic asks get a
    fixed Gujarati reply with no LLM call (the wording is hand-written, so it never drifts).
- "Thank you, but one more question" keeps the call open; "money transfer" is not a request
  for a manager; "I don't need a manager" is not either.
- The LLM can call only the declared banking tools, and their results go back to it before it replies.
- Tools never invent data (no made-up transactions).

## Run it

Backend (Python 3.11+):

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r backend/requirements.txt
cp backend/.env.example backend/.env   # add OPENAI_API_KEY and SARVAM_API_KEY
cd backend && uvicorn app.main:app --port 8001 --reload
```

Frontend:

```bash
cd frontend && npm install && npm run dev
```

Open http://localhost:3000, then **Open console** → pick a customer → **Call in Gujarati**.
Without keys the app still runs: the agent uses grounded rule-based replies and the call is
text only. The sidebar shows which engines are live.

## Measured with live Sarvam

`tests/benchmark_sarvam.py` runs the agent's real sentences for all five cases (36 unique)
through Bulbul v3 and back through Saaras v3. Results: [`tests/results/sarvam_benchmark.json`](tests/results/sarvam_benchmark.json)
(measured 2026-12-09 from a home connection in India).

| Measure | P50 | P90 |
| --- | --- | --- |
| Bulbul v3 TTS, one sentence (network) | 1.16 s | 2.15 s |
| TTS from the audio cache | < 1 ms | < 1 ms |
| Saaras v3 STT, one sentence | 0.64 s | 1.29 s |
| First audio of a long reply, without quick start | 1.41 s | 1.59 s |
| First audio of a long reply, **with quick start** | **0.54 s** | 0.60 s |

- Round trip text → speech → text: median character error 0 % on sentences without digits.
  Digits come back as Gujarati words ("₹49,847" → spoken amount), which is correct speech.
- Customer replies through real STT: 16 of 16 consent and last-4 answers (two voices, digits
  spoken as words or numbers) were understood by the agent.
- Browser audio (webm/opus and mp4/aac) transcribes correctly at ~0.5 s.
- Not measured here: OpenAI latency (no key in this run) and real callers on a phone line.

```bash
cd backend && PYTHONPATH=. python ../tests/benchmark_sarvam.py   # needs SARVAM_API_KEY
```

## Tests

```bash
cd backend && pytest tests ../tests/test_architectural_improvements.py ../tests/test_five_cases_e2e.py \
  ../tests/test_handoff_manager.py ../tests/test_tools_and_safety.py ../tests/test_verification.py
```

`backend/tests/test_call_robustness.py` asks every step from many angles (Gujarati, Roman
Gujarati, English; yes/no/busy; digits as numerals, Gujarati numerals and words; OTPs,
injection, off-topic) with the LLM switched off, and checks that no account fact is spoken
before verification in any of the five cases.
`backend/tests/test_voice_session.py` drives the real WebSocket call loop with a fake TTS:
greeting, verification, reconnect, filler rules, manager voice, tool calls, LLM→TTS
streaming order, supervisor auth and private-field stripping. The
`benchmark_*` and `test_deepeval_*` files in `tests/` need real API keys (DeepEval is skipped
when it is not installed). No case amount, reference or name is written in prompts or node
code: everything is read from the account snapshot, and a test changes the snapshot to prove it.

## Limitations

- Accounts are seeded in memory; there is no core-banking integration.
- Calls run in the browser (mic + speakers), not over a phone line.
- Call state is held in one server process; scaling out needs a shared store such as Redis.
- Speech-to-text is per utterance (batch HTTP), not streaming.
- The supervisor endpoints are open unless `SUPERVISOR_TOKEN` is set; set it in any shared deployment.
- Sarvam latency is measured (above); OpenAI latency and a real phone network are not.
- Verification is last-4 digits of the account, which is weak on its own; a real bank adds an OTP or voice biometrics.
