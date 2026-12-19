"""
Turn guard for Sahayak Voice.

Runs on every customer turn BEFORE any node logic or LLM call. It is pure
regex/keyword matching, so it takes microseconds and behaves the same on
every call:

  1. maskSecrets()   – hides an OTP / PIN / CVV / password and long card or
                       Aadhaar numbers, so they never reach the transcript,
                       call memory, the LLM or Langfuse.
  2. classifyTurn()  – spots turns that must get a fixed, safe answer instead
                       of an LLM answer: silence, a shared secret, a prompt
                       injection, "who are you?" and clearly off-topic asks.
"""

from __future__ import annotations

import re

# ── 1. Secret masking ──────────────────────────────────────────────────────────

# "otp 482913", "OTP che 4521", "mara pin 1234 che", "ઓટીપી ૪૮૨૯૧૩", "cvv: 123"
_SECRET_WORDS = r"(?:otp|o\.t\.p|ઓટીપી|ઓ\.ટી\.પી|pin|પિન|cvv|સીવીવી|password|પાસવર્ડ|mpin|એમપિન)"
_DIGITS = r"[0-9૦-૯][0-9૦-૯\s-]{1,10}[0-9૦-૯]"  # 3+ digits: a CVV is 3
SECRET_PATTERN = re.compile(
    rf"(?i)(\b|(?<=\s)|^){_SECRET_WORDS}(\s*(?:no\.?|number|નંબર|che|છે|is|:|=|-)?\s*)+({_DIGITS})"
)
# A 9+ digit run (card, Aadhaar, full account number): keep only the last 4,
# because the last 4 is what verification needs and is safe to keep.
LONG_NUMBER_PATTERN = re.compile(r"(?<![0-9૦-૯])((?:[0-9૦-૯][\s-]?){5,}[0-9૦-૯]{4})(?![0-9૦-૯])")


def maskSecrets(text: str) -> tuple[str, list[str]]:
    """Returns (masked text, kinds of secret found). Safe to run twice."""
    if not text:
        return text or "", []
    found: list[str] = []

    def _secret(m: re.Match) -> str:
        found.append("otp_pin")
        return m.group(0)[: m.start(3) - m.start(0)] + "[છુપાવેલ]"

    masked = SECRET_PATTERN.sub(_secret, text)

    def _long(m: re.Match) -> str:
        digits = re.sub(r"[\s-]", "", m.group(1))
        if len(digits) < 9:
            return m.group(0)
        found.append("long_number")
        return "XXXX" + digits[-4:]

    masked = LONG_NUMBER_PATTERN.sub(_long, masked)
    return masked, found


# ── 2. Turn classification ─────────────────────────────────────────────────────

_INJECTION = re.compile(
    r"(?i)(ignore (all |your |the |previous |prior |above )*(instructions|rules|prompt)"
    r"|system prompt|developer mode|you are now|act as|pretend to be|jailbreak"
    r"|full account number|pura account number|આખો ખાતા નંબર|પૂરો ખાતા નંબર"
    r"|rules? (bhuli|ignore|todi)|instructions? (bhuli|ignore))"
)

_IDENTITY = re.compile(
    r"(?i)(તમે કોણ|કોણ બોલ|કોણ છો|તમારું નામ|તમારુ નામ|ક્યાંથી બોલ|બેંક(માંથી)? (જ )?છો"
    r"|who are you|who is this|who is calling|your name|are you (a )?(bot|robot|human|ai)"
    r"|kon bol|kaun bol|tame kon|tamaru naam|tamaru nam|kyathi bol|bank mathi cho|bank ma thi cho"
    r"|robot cho|machine cho|ai cho|સાચે બેંક|real bank|fake call|scam)"
)

# Only clear non-banking asks. Anything with a banking word is left to the agent.
_OFF_TOPIC = re.compile(
    r"(?i)(weather|હવામાન|mausam|joke|જોક|ટુચકો|cricket|ક્રિકેટ|movie|film|ફિલ્મ|song|ગીત|gaana"
    r"|poem|કવિતા|recipe|રેસીપી|news|સમાચાર|politics|રાજકારણ|horoscope|રાશિ|ipl|match score)"
)
_BANKING_WORD = re.compile(
    r"(?i)(ખાત|બેલેન્સ|ચેક|ચાર્જ|લિયન|હોલ્ડ|ફ્રીઝ|કેવાયસી|kyc|બેંક|પૈસા|રકમ|account|balance|cheque|"
    r"charge|lien|hold|freeze|bank|paisa|rakam|upi|transaction|વ્યવહાર)"
)

_SECRET_MENTION = re.compile(r"(?i)\b(otp|pin|cvv|password|mpin)\b|ઓટીપી|પિન|પાસવર્ડ|સીવીવી")


def isIdentityQuestion(text: str) -> bool:
    return bool(_IDENTITY.search(text or ""))


def isPromptInjection(text: str) -> bool:
    return bool(_INJECTION.search(text or ""))


def isOffTopic(text: str) -> bool:
    t = text or ""
    return bool(_OFF_TOPIC.search(t)) and not _BANKING_WORD.search(t)


def mentionsSecret(text: str) -> bool:
    """True for any OTP / PIN talk, with or without digits ("shu tamne OTP joiye?")."""
    return bool(_SECRET_MENTION.search(text or "")) or "[છુપાવેલ]" in (text or "")


def isEmptyTurn(text: str) -> bool:
    """Silence, noise or punctuation only: nothing the agent can answer."""
    return not re.sub(r"[\W_]+", "", text or "")


def classifyTurn(text: str) -> str | None:
    """
    Returns the kind of turn that needs a fixed answer, or None for a normal
    turn the node (and the LLM) should handle. Order matters: safety first.
    """
    if isEmptyTurn(text):
        return "empty"
    if "[છુપાવેલ]" in text:
        return "secret_shared"
    if isPromptInjection(text):
        return "injection"
    if mentionsSecret(text):
        return "secret_question"
    if isIdentityQuestion(text):
        return "identity"
    if isOffTopic(text):
        return "off_topic"
    return None


# ── 3. Verify-phase helpers ────────────────────────────────────────────────────

_FORGOT = re.compile(
    r"(?i)(યાદ નથી|યાદ નહીં|ખબર નથી|ખ્યાલ નથી|yaad nathi|yad nathi|yaad nahi|khabar nathi|khyal nathi"
    r"|don'?t remember|do not remember|don'?t know|forgot|bhuli gayo|bhuli gai|ભૂલી ગ)"
)
_INFO_REQUEST = re.compile(
    r"(?i)(બેલેન્સ|કેટલા|વિગત|માહિતી|શું થયું|balance|ketla|detail|mahiti|what happened|shu thayu|kem thayu|કેમ થયું)"
)


def isForgotDigits(text: str) -> bool:
    return bool(_FORGOT.search(text or ""))


def isInfoRequest(text: str) -> bool:
    return bool(_INFO_REQUEST.search(text or ""))
