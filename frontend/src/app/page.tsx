"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import sampleCalls from "@/lib/sampleCalls.json";
import "./home.css";

/* sampleCalls.json holds real output of the agent's deterministic path
   (greet → consent → verify → explain) for each seeded account, generated
   from backend/app. The English lines are translations for this page. */

type SampleCall = (typeof sampleCalls)[number];
type Lang = "en" | "gu";

const REPO = "https://github.com/UTSAVPANCHAL2006/SahayakVoice";
const inr = (n: number) => `₹${n.toLocaleString("en-IN")}`;
const first = (name: string) => name.split(" ")[0];

const CASE_META: Record<string, { short: string; icon: string; facts: (c: SampleCall) => [string, string][] }> = {
  CHEQUE_BOUNCE: {
    short: "Cheque bounce", icon: "₹",
    facts: () => [["Cheque", "#847293"], ["Amount", "₹49,847"], ["Return charge", "₹523"], ["Reason", "Insufficient funds"]],
  },
  LIEN: {
    short: "Lien", icon: "⚖",
    facts: (c) => [["Lien", inr(c.holdAmountInr)], ["Still usable", inr(c.availableBalanceInr)], ["Order", "IT-ATTACH-2026-8891"], ["Authority", "Income Tax Dept."]],
  },
  HOLD: {
    short: "UPI hold", icon: "⏳",
    facts: (c) => [["On hold", inr(c.holdAmountInr)], ["Available", inr(c.availableBalanceInr)], ["Reference", "UPI-HOLD-2026-3021"], ["Clears in", "2 working days"]],
  },
  DEBIT_FREEZE: {
    short: "Debit freeze", icon: "❄",
    facts: (c) => [["Balance (safe)", inr(c.ledgerBalanceInr)], ["Reason", "Re-KYC pending"], ["Credits", "Still allowed"], ["Fix", "Branch visit, free"]],
  },
  INOPERATIVE: {
    short: "Inoperative", icon: "◌",
    facts: (c) => [["Balance (safe)", inr(c.ledgerBalanceInr)], ["Last activity", "14 Aug 2024"], ["Reactivation", "Free"], ["Where", "Home branch"]],
  },
};

const STACK = [
  "LangGraph", "OpenAI GPT-4o-mini", "Sarvam Saaras v3 · STT", "Sarvam Bulbul v3 · TTS",
  "FastAPI", "WebSockets", "Next.js 15", "Langfuse", "pytest",
];

const PROBLEMS = [
  {
    k: "Too many calls",
    today: "Relationship managers can't phone every customer whose cheque bounced or whose account got frozen. Most only find out at the ATM.",
    sahayak: "The agent works the whole outreach queue, one call per account problem.",
  },
  {
    k: "Wrong language",
    today: "Robo-calls read an English or Hindi script. Many customers in Gujarat are most comfortable in Gujarati, especially about money.",
    sahayak: "Every spoken word is Gujarati: greeting, verification, numbers and answers.",
  },
  {
    k: "No answers",
    today: "An IVR message can't answer “why was I charged ₹523?” or “when will my money be released?”. People call the branch instead.",
    sahayak: "Follow-up questions get exact answers from the account record, or a human manager.",
  },
];

const FLOW = [
  { id: "Greet", sub: "Who & why", kind: "rule", text: "Says the customer's name and why the bank is calling. No account facts yet." },
  { id: "Consent", sub: "Two minutes?", kind: "rule", text: "“Can you talk for two minutes?” Driving, busy or “later” ends the call politely." },
  { id: "Verify", sub: "Last 4 digits", kind: "rule", text: "The last 4 digits, spoken any way: numerals, Gujarati words or English words. One guess per answer, three tries in all." },
  { id: "Fetch", sub: "Load record", kind: "rule", text: "The account snapshot is loaded only after verification passes." },
  { id: "Explain", sub: "Exact numbers", kind: "rule", text: "A number-exact explanation from a template. No LLM, so nothing can be hallucinated." },
  { id: "Converse", sub: "Follow-ups", kind: "llm", text: "GPT-4o-mini answers follow-ups in Gujarati, grounded in the snapshot and case rules. Its reply streams into speech sentence by sentence." },
  { id: "Handoff", sub: "Human manager", kind: "llm", text: "On request a senior-manager persona takes over in a male voice, opens with the customer's open question, then answers with the LLM." },
  { id: "Close", sub: "Warm goodbye", kind: "rule", text: "A warm goodbye. “Thanks, but one more question” keeps the call open." },
];

const TURN = [
  { lane: "Customer", label: "speaks, then pauses", from: 0, to: 28, tone: "user" },
  { lane: "STT", label: "Saaras v3", from: 28, to: 38, tone: "stt" },
  { lane: "Agent", label: "GPT-4o-mini streams JSON", from: 38, to: 76, tone: "llm" },
  { lane: "Voice", label: "filler if > 450 ms", from: 42, to: 52, tone: "filler" },
  { lane: "Voice", label: "sentence 1", from: 54, to: 70, tone: "tts" },
  { lane: "Voice", label: "sentence 2", from: 70, to: 86, tone: "tts" },
  { lane: "Voice", label: "sentence 3", from: 86, to: 100, tone: "tts" },
];

const VOICE_FEATURES: [string, string][] = [
  ["LLM → speech streaming", "Each sentence of the model's reply goes to TTS the moment it is written. The customer hears the answer before the model has finished it."],
  ["Adaptive filler", "A cached “One moment” plays only if the model is still silent after 450 ms. Instant turns never get one."],
  ["Barge-in", "The socket keeps listening while the agent talks. Speaking cancels the reply mid-sentence."],
  ["Hands-free turns", "Voice activity detection ends the customer's turn after a short pause. Nobody presses a button."],
  ["Native names", "Customers are addressed in Gujarati script with the right honorific (bhai or ben), never a Latin name inside Gujarati speech."],
  ["Resume on reconnect", "A dropped socket rejoins the same call instead of greeting the customer again."],
];

const GUARDS = [
  { t: "Facts only after verification", d: "Balances and case details stay locked until the last 4 digits match." },
  { t: "The answer never reaches the browser", d: "Expected digits and the mobile number are stripped from public APIs and call state. The supervisor view takes a token." },
  { t: "One utterance, one try", d: "Reading out a long string of numbers can't brute-force the check." },
  { t: "Grounded fallbacks", d: "If the LLM is down or silent, replies come from case rules over the same snapshot." },
  { t: "Tool allow-list", d: "Only 9 declared banking tools. Their results go back to the model before it speaks." },
  { t: "No invented data", d: "A dormant account never gets made-up transactions. Tools return only what is on record." },
];

const NUMBERS = [
  { n: 8, l: "LangGraph nodes" },
  { n: 5, l: "Real-world account cases" },
  { n: 9, l: "Banking tools" },
  { n: 45, l: "Automated tests" },
];

/* ── hooks ───────────────────────────────────────────────────────────── */

function usePrefersReducedMotion() {
  const [reduced, setReduced] = useState(false);
  useEffect(() => {
    const mq = window.matchMedia("(prefers-reduced-motion: reduce)");
    const update = () => setReduced(mq.matches);
    update();
    mq.addEventListener("change", update);
    return () => mq.removeEventListener("change", update);
  }, []);
  return reduced;
}

/** Adds .is-in to every [data-reveal] element when it scrolls into view. */
function useReveal() {
  useEffect(() => {
    const els = Array.from(document.querySelectorAll<HTMLElement>("[data-reveal]"));
    const io = new IntersectionObserver(
      (entries) => entries.forEach((e) => {
        if (e.isIntersecting) {
          e.target.classList.add("is-in");
          io.unobserve(e.target);
        }
      }),
      { rootMargin: "0px 0px -10% 0px", threshold: 0.12 },
    );
    els.forEach((el) => io.observe(el));
    return () => io.disconnect();
  }, []);
}

function CountUp({ to }: { to: number }) {
  const ref = useRef<HTMLSpanElement>(null);
  const [val, setVal] = useState(0);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    let raf = 0;
    const io = new IntersectionObserver(([e]) => {
      if (!e.isIntersecting) return;
      io.disconnect();
      const t0 = performance.now();
      const step = (t: number) => {
        const p = Math.min(1, (t - t0) / 900);
        setVal(Math.round(to * (1 - Math.pow(1 - p, 3))));
        if (p < 1) raf = requestAnimationFrame(step);
      };
      raf = requestAnimationFrame(step);
    });
    io.observe(el);
    return () => { io.disconnect(); cancelAnimationFrame(raf); };
  }, [to]);
  return <span ref={ref}>{val}</span>;
}

/* ── pieces ──────────────────────────────────────────────────────────── */

function Logo() {
  return (
    <Link href="/" className="sv-logo" aria-label="Sahayak Voice home">
      <span className="sv-logo__mark" aria-hidden>
        <i /><i /><i /><i /><i />
      </span>
      <span>Sahayak<span className="sv-logo__dim"> Voice</span></span>
    </Link>
  );
}

function Orb({ speaking }: { speaking: boolean }) {
  return (
    <div className={`sv-orb ${speaking ? "is-speaking" : ""}`} aria-hidden>
      <span className="sv-orb__ring" />
      <span className="sv-orb__ring" />
      <span className="sv-orb__ring" />
      <span className="sv-orb__core" />
      <span className="sv-orb__wave"><i /><i /><i /><i /><i /></span>
    </div>
  );
}

function LangToggle({ lang, setLang }: { lang: Lang; setLang: (l: Lang) => void }) {
  return (
    <div className="sv-lang" role="group" aria-label="Transcript language">
      <button className={lang === "en" ? "is-on" : ""} aria-pressed={lang === "en"} onClick={() => setLang("en")}>English</button>
      <button className={lang === "gu" ? "is-on" : ""} aria-pressed={lang === "gu"} onClick={() => setLang("gu")}>Gujarati</button>
    </div>
  );
}

/** Plays the real transcripts like a live call, a few characters at a time. */
function LiveCall() {
  const reduced = usePrefersReducedMotion();
  const [lang, setLang] = useState<Lang>("en");
  const [caseIdx, setCaseIdx] = useState(0);
  const [msgIdx, setMsgIdx] = useState(0);
  const [chars, setChars] = useState(0);
  const logRef = useRef<HTMLOListElement>(null);
  const call = sampleCalls[caseIdx];
  const msgs = call.messages;
  const textOf = (m: (typeof msgs)[number]) => (lang === "en" ? m.en : m.content);
  const current = msgs[Math.min(msgIdx, msgs.length - 1)];
  const currentText = textOf(current);
  const finished = msgIdx >= msgs.length;

  useEffect(() => {
    if (reduced) { setMsgIdx(msgs.length); return; }
    let t: ReturnType<typeof setTimeout>;
    if (finished) {
      t = setTimeout(() => { setCaseIdx((i) => (i + 1) % sampleCalls.length); setMsgIdx(0); setChars(0); }, 3600);
    } else if (chars < currentText.length) {
      const speed = current.role === "user" ? 34 : 16;
      t = setTimeout(() => setChars((c) => Math.min(currentText.length, c + 2)), speed);
    } else {
      t = setTimeout(() => { setMsgIdx((i) => i + 1); setChars(0); }, current.role === "user" ? 500 : 900);
    }
    return () => clearTimeout(t);
  }, [reduced, finished, chars, current, currentText, msgs.length]);

  useEffect(() => {
    const el = logRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [chars, msgIdx]);

  const speaking = !finished && current.role === "assistant";
  const phaseLabel = finished ? "Explained · listening" : msgIdx === 0 ? "Greeting" : msgIdx <= 2 ? "Consent → verify" : "Verified · explaining";
  const customerFirst = first(call.customerName);

  return (
    <div className="sv-stage">
      <div className="sv-stage__left">
        <Orb speaking={speaking} />
        <div className="sv-stage__status">
          <span className={`sv-dot ${speaking ? "is-hot" : ""}`} />
          {speaking ? "Sahayak is speaking" : finished ? "Waiting for the customer" : `${customerFirst} is speaking`}
        </div>
        <div className="sv-stage__phase mono">{phaseLabel}</div>
        <div className="sv-cases" role="tablist" aria-label="Choose a case">
          {sampleCalls.map((c, i) => (
            <button
              key={c.accountId}
              role="tab"
              aria-selected={i === caseIdx}
              className={i === caseIdx ? "is-on" : ""}
              onClick={() => { setCaseIdx(i); setMsgIdx(reduced ? sampleCalls[i].messages.length : 0); setChars(0); }}
            >
              {CASE_META[c.primaryIssue]?.short}
            </button>
          ))}
        </div>
      </div>

      <div className="sv-phone">
        <div className="sv-phone__top">
          <div className="sv-phone__avatar">{call.customerName.split(" ").map((p) => p[0]).join("")}</div>
          <div className="sv-phone__who">
            <b>{call.customerName}</b>
            <span>{call.caseLabel} · <span className="mono">{call.maskedAcct.replace("XXXX", "•••• ")}</span></span>
          </div>
          <LangToggle lang={lang} setLang={(l) => { setLang(l); setChars(0); }} />
        </div>
        <ol className="sv-phone__log" ref={logRef} aria-live="polite">
          {msgs.slice(0, Math.min(msgIdx + 1, msgs.length)).map((m, i) => {
            const full = textOf(m);
            const text = i < msgIdx || reduced ? full : full.slice(0, chars);
            return (
              <li key={`${call.accountId}-${i}`} className={`sv-bubble sv-bubble--${m.role}`}>
                <span className="sv-bubble__who">{m.role === "assistant" ? "Sahayak" : customerFirst}</span>
                <p lang={lang === "gu" ? "gu" : "en"}>
                  {text}
                  {i === msgIdx && !finished && !reduced && <span className="sv-caret" aria-hidden />}
                </p>
              </li>
            );
          })}
        </ol>
        <div className="sv-phone__facts">
          {CASE_META[call.primaryIssue]?.facts(call).slice(0, 3).map(([k, v]) => (
            <div key={k}><span>{k}</span><b className="mono">{v}</b></div>
          ))}
        </div>
      </div>
    </div>
  );
}

function FlowTrack() {
  const [active, setActive] = useState(5);
  return (
    <div className="sv-flow" data-reveal>
      <div className="sv-flow__track" aria-hidden>
        <span className="sv-flow__pulse" />
      </div>
      <ol className="sv-flow__nodes">
        {FLOW.map((n, i) => (
          <li key={n.id}>
            <button
              className={`sv-node ${n.kind === "llm" ? "is-llm" : ""} ${active === i ? "is-on" : ""}`}
              onMouseEnter={() => setActive(i)}
              onFocus={() => setActive(i)}
              onClick={() => setActive(i)}
            >
              <span className="sv-node__dot">{i + 1}</span>
              <b>{n.id}</b>
              <span>{n.sub}</span>
            </button>
          </li>
        ))}
      </ol>
      <div className="sv-flow__detail" key={active}>
        <span className={`sv-tag ${FLOW[active].kind === "llm" ? "is-llm" : ""}`}>
          {FLOW[active].kind === "llm" ? "LLM step" : "Deterministic step"}
        </span>
        <p>{FLOW[active].text}</p>
      </div>
    </div>
  );
}

function CaseExplorer() {
  const [idx, setIdx] = useState(0);
  const c = sampleCalls[idx];
  const last = [...c.messages].reverse().find((m) => m.role === "assistant");
  return (
    <div className="sv-explorer" data-reveal>
      <div className="sv-explorer__list" role="tablist" aria-label="Account cases">
        {sampleCalls.map((s, i) => (
          <button key={s.accountId} role="tab" aria-selected={i === idx} className={i === idx ? "is-on" : ""} onClick={() => setIdx(i)}>
            <span className="sv-explorer__icon" aria-hidden>{CASE_META[s.primaryIssue]?.icon}</span>
            <span>
              <b>{s.caseLabel}</b>
              <small>{s.customerName}</small>
            </span>
          </button>
        ))}
      </div>
      <div className="sv-explorer__card" key={c.accountId}>
        <div className="sv-explorer__head">
          <span className="mono">{c.accountId}</span>
          <span className="sv-tag">Demo account</span>
        </div>
        <div className="sv-explorer__facts">
          {CASE_META[c.primaryIssue]?.facts(c).map(([k, v]) => (
            <div key={k}><span>{k}</span><b className="mono">{v}</b></div>
          ))}
        </div>
        <div className="sv-explorer__say">
          <span>What the agent says after verification</span>
          <p>{last?.en}</p>
          <p className="sv-explorer__gu" lang="gu">{last?.content}</p>
        </div>
      </div>
    </div>
  );
}

function Architecture() {
  return (
    <div className="sv-arch" data-reveal>
      <svg viewBox="0 0 960 300" role="img" aria-label="Browser connects over a WebSocket to the FastAPI voice session, which runs the LangGraph agent with tools and the LLM, and calls Sarvam for speech.">
        <defs>
          <linearGradient id="svg-accent" gradientUnits="userSpaceOnUse" x1="0" y1="0" x2="960" y2="0">
            <stop offset="0" stopColor="#ff7a1a" />
            <stop offset="1" stopColor="#f43f75" />
          </linearGradient>
        </defs>
        {[
          "M190 150 H300", "M480 150 H590", "M690 110 V62 H760", "M690 190 V238 H760", "M390 110 V60", "M390 190 V240",
        ].map((d) => (
          <g key={d}>
            <path d={d} className="sv-arch__line" />
            <path d={d} className="sv-arch__flow" />
          </g>
        ))}
        <g className="sv-arch__box">
          <rect x="20" y="105" width="170" height="90" rx="16" />
          <text x="105" y="143">Browser</text>
          <text x="105" y="165" className="sub">mic · VAD · audio queue</text>
        </g>
        <g className="sv-arch__box is-hot">
          <rect x="300" y="105" width="180" height="90" rx="16" />
          <text x="390" y="143">Voice session</text>
          <text x="390" y="165" className="sub">FastAPI WebSocket</text>
        </g>
        <g className="sv-arch__box">
          <rect x="300" y="10" width="180" height="50" rx="14" />
          <text x="390" y="40" className="sub">Sarvam Saaras · STT</text>
        </g>
        <g className="sv-arch__box">
          <rect x="300" y="240" width="180" height="50" rx="14" />
          <text x="390" y="270" className="sub">Sarvam Bulbul · TTS</text>
        </g>
        <g className="sv-arch__box is-hot">
          <rect x="590" y="105" width="200" height="90" rx="16" />
          <text x="690" y="143">LangGraph agent</text>
          <text x="690" y="165" className="sub">8 nodes · call state</text>
        </g>
        <g className="sv-arch__box">
          <rect x="760" y="32" width="180" height="60" rx="14" />
          <text x="850" y="67" className="sub">GPT-4o-mini · streaming</text>
        </g>
        <g className="sv-arch__box">
          <rect x="760" y="208" width="180" height="60" rx="14" />
          <text x="850" y="243" className="sub">Banking tools · snapshot</text>
        </g>
      </svg>
    </div>
  );
}

/* ── page ────────────────────────────────────────────────────────────── */

export default function Home() {
  useReveal();

  return (
    <div className="sv">
      <div className="sv-aurora" aria-hidden><i /><i /><i /></div>
      <div className="sv-grid" aria-hidden />

      <header className="sv-nav">
        <Logo />
        <nav aria-label="Sections">
          <a href="#why">Why</a>
          <a href="#flow">How it works</a>
          <a href="#cases">Cases</a>
          <a href="#voice">Voice</a>
          <a href="#build">Engineering</a>
        </nav>
        <div className="sv-nav__cta">
          <a href={REPO} target="_blank" rel="noreferrer" className="sv-btn sv-btn--ghost">GitHub</a>
          <Link href="/dashboard" className="sv-btn sv-btn--primary">Launch console</Link>
        </div>
      </header>

      <main>
        <section className="sv-hero">
          <a href="#voice" className="sv-badge">
            <span className="sv-badge__new">New</span> LLM replies now stream straight into speech <span aria-hidden>→</span>
          </a>
          <h1 className="sv-h1">
            Bank calls that speak <span className="sv-h1__accent">Gujarati.</span>
          </h1>
          <p className="sv-lede">
            Sahayak is a voice agent that phones customers about a problem on their account,
            verifies them, explains it with the exact numbers from the bank&apos;s records, answers
            their questions, and hands the call to a human manager when they ask.
          </p>
          <div className="sv-hero__cta">
            <Link href="/dashboard" className="sv-btn sv-btn--primary sv-btn--lg">Place a demo call</Link>
            <a href="#flow" className="sv-btn sv-btn--ghost sv-btn--lg">See how a call runs</a>
          </div>
          <LiveCall />
          <p className="sv-hero__note">Real agent output for the five demo accounts. Calls run in Gujarati; switch the transcript to see the original.</p>
        </section>

        <div className="sv-marquee" aria-label="Built with">
          <div className="sv-marquee__track">
            {[...STACK, ...STACK].map((s, i) => <span key={i} aria-hidden={i >= STACK.length}>{s}</span>)}
          </div>
        </div>

        <section className="sv-section" id="why">
          <div className="sv-head" data-reveal>
            <span className="sv-kicker">The problem</span>
            <h2 className="sv-h2">Account problems need a conversation, not a robo-call.</h2>
            <p className="sv-sub">
              A bounced cheque, a tax lien or a frozen account worries people. They want to know why,
              how much, and what to do next, in the language they think in.
            </p>
          </div>
          <div className="sv-problems">
            {PROBLEMS.map((p, i) => (
              <article key={p.k} className="sv-problem" data-reveal style={{ transitionDelay: `${i * 90}ms` }}>
                <h3>{p.k}</h3>
                <div className="sv-problem__row">
                  <span className="sv-problem__tag">Today</span>
                  <p>{p.today}</p>
                </div>
                <div className="sv-problem__row is-good">
                  <span className="sv-problem__tag">With Sahayak</span>
                  <p>{p.sahayak}</p>
                </div>
              </article>
            ))}
          </div>
        </section>

        <section className="sv-section" id="flow">
          <div className="sv-head" data-reveal>
            <span className="sv-kicker">How a call runs</span>
            <h2 className="sv-h2">Rules first. A model only where it helps.</h2>
            <p className="sv-sub">
              Every call walks the same LangGraph state machine. Identity, consent and the first
              explanation are deterministic: instant and impossible to hallucinate. Only the open
              conversation and the manager&apos;s answers use the LLM. Hover a step.
            </p>
          </div>
          <FlowTrack />
        </section>

        <section className="sv-section" id="cases">
          <div className="sv-head" data-reveal>
            <span className="sv-kicker">Five real-world cases</span>
            <h2 className="sv-h2">The calls a branch makes every day.</h2>
            <p className="sv-sub">Each demo account carries the exact figures the agent may say. Prompts read them at runtime.</p>
          </div>
          <CaseExplorer />
        </section>

        <section className="sv-section" id="voice">
          <div className="sv-head" data-reveal>
            <span className="sv-kicker">Voice engineering</span>
            <h2 className="sv-h2">Built so silence never gives the machine away.</h2>
            <p className="sv-sub">Every live turn reports its own latency in the console: agent time and time to the first spoken sentence.</p>
          </div>
          <div className="sv-turn" data-reveal>
            <div className="sv-turn__head">
              <b>Anatomy of one turn</b>
              <span>Illustrative timing</span>
            </div>
            <div className="sv-turn__lanes">
              {["Customer", "STT", "Agent", "Voice"].map((lane) => (
                <div key={lane} className="sv-lane">
                  <span className="sv-lane__name">{lane}</span>
                  <div className="sv-lane__bar">
                    {TURN.filter((s) => s.lane === lane).map((s) => (
                      <span
                        key={s.label}
                        className={`sv-seg sv-seg--${s.tone}`}
                        style={{ left: `${s.from}%`, width: `${s.to - s.from}%`, animationDelay: `${s.from * 22}ms` }}
                      >
                        {s.label}
                      </span>
                    ))}
                  </div>
                </div>
              ))}
              <span className="sv-turn__cursor" aria-hidden />
            </div>
          </div>
          <div className="sv-voicegrid">
            {VOICE_FEATURES.map(([t, d], i) => (
              <div key={t} className="sv-feature" data-reveal style={{ transitionDelay: `${(i % 3) * 80}ms` }}>
                <h3>{t}</h3>
                <p>{d}</p>
              </div>
            ))}
          </div>
        </section>

        <section className="sv-section" id="safety">
          <div className="sv-head" data-reveal>
            <span className="sv-kicker">Safety</span>
            <h2 className="sv-h2">A bank call has to be right before it is clever.</h2>
          </div>
          <div className="sv-guards">
            {GUARDS.map((g, i) => (
              <div key={g.t} className="sv-guard" data-reveal style={{ transitionDelay: `${(i % 3) * 80}ms` }}>
                <span className="sv-guard__icon" aria-hidden>
                  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round"><path d="M20 6 9 17l-5-5" /></svg>
                </span>
                <h3>{g.t}</h3>
                <p>{g.d}</p>
              </div>
            ))}
          </div>
        </section>

        <section className="sv-section" id="build">
          <div className="sv-head" data-reveal>
            <span className="sv-kicker">Under the hood</span>
            <h2 className="sv-h2">One WebSocket per call. One graph per conversation.</h2>
          </div>
          <Architecture />
          <div className="sv-numbers">
            {NUMBERS.map((x) => (
              <div key={x.l} className="sv-number" data-reveal>
                <b><CountUp to={x.n} /></b>
                <span>{x.l}</span>
              </div>
            ))}
          </div>
          <div className="sv-honest" data-reveal>
            <div>
              <h3>What works today</h3>
              <ul>
                <li>Full call in the browser: mic in, Gujarati voice out</li>
                <li>LLM replies stream into speech, sentence by sentence</li>
                <li>Runs without API keys: rule-based replies, text only</li>
                <li>WebSocket loop tested end to end with a fake voice</li>
              </ul>
            </div>
            <div>
              <h3>What it is not, yet</h3>
              <ul>
                <li>Accounts are seeded in memory, not a core-banking system</li>
                <li>Calls run in the browser, not over a phone line</li>
                <li>Call state lives in one server process</li>
                <li>Speech-to-text is per utterance, not streaming</li>
              </ul>
            </div>
          </div>
        </section>

        <section className="sv-cta" data-reveal>
          <h2 className="sv-h2">Pick a customer. Place the call.</h2>
          <p className="sv-sub">Speak or type as the customer. The console shows the call flow, the verification state, every turn and its latency.</p>
          <div className="sv-hero__cta">
            <Link href="/dashboard" className="sv-btn sv-btn--primary sv-btn--lg">Launch console</Link>
            <a href={REPO} target="_blank" rel="noreferrer" className="sv-btn sv-btn--ghost sv-btn--lg">Read the code</a>
          </div>
        </section>
      </main>

      <footer className="sv-footer">
        <div className="sv-footer__row">
          <Logo />
          <span>LangGraph · OpenAI · Sarvam AI · FastAPI · Next.js</span>
        </div>
        <div className="sv-footer__word" aria-hidden>Sahayak</div>
      </footer>
    </div>
  );
}
