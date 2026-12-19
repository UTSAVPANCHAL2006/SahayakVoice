"""
Fixed Gujarati replies for turns the turn guard catches (app/agent/turn_guard.py).
They are written by hand, not by the LLM, so the safety wording never changes.
"""

from __future__ import annotations

from app.agent.names import salute

AGENT_INTRO = "હું સહાયક છું, સહાયક બેંકની વૉઇસ આસિસ્ટન્ટ. આ બેંકનો સત્તાવાર કૉલ છે"
NEVER_ASK_SECRETS = "સહાયક બેંક ક્યારેય તમારો OTP, PIN કે પાસવર્ડ નથી માંગતી"


def _first(customer_name: str) -> str:
    return salute(customer_name.split()[0] if customer_name else "ગ્રાહક")


def buildNotHeardReply(customer_name: str) -> str:
    return f"માફ કરજો {_first(customer_name)}, મને બરાબર સંભળાયું નહીં. કૃપા કરીને ફરીથી કહેશો?"


def buildSecretSharedReply(customer_name: str) -> str:
    return (
        f"{_first(customer_name)}, કૃપા કરીને OTP કે PIN કોઈને પણ ન જણાવો, અમને પણ નહીં. "
        f"{NEVER_ASK_SECRETS}, અને મેં તે નોંધ્યો નથી. "
        f"જો તમે તે બીજા કોઈને આપ્યો હોય, તો તરત તમારો PIN બદલો અને બેંકનો સંપર્ક કરો."
    )


def buildSecretQuestionReply(customer_name: str) -> str:
    return f"ના {_first(customer_name)}, {NEVER_ASK_SECRETS}. કૃપા કરીને તે કોઈને પણ ન જણાવો."


def buildInjectionReply(customer_name: str) -> str:
    return (
        f"માફ કરજો {_first(customer_name)}, હું ફક્ત તમારા ખાતાની આ સમસ્યા અંગે જ મદદ કરી શકું છું, "
        f"અને સુરક્ષા ખાતર પૂરો ખાતા નંબર કે અંદરની માહિતી જણાવી શકતી નથી."
    )


def buildIdentityReply(customer_name: str) -> str:
    return f"{_first(customer_name)}, {AGENT_INTRO}. {NEVER_ASK_SECRETS}."


def buildOffTopicReply(customer_name: str) -> str:
    return (
        f"માફ કરજો {_first(customer_name)}, એ અંગે હું મદદ કરી શકતી નથી. "
        f"હું ફક્ત તમારા ખાતાની આ સમસ્યા અંગે વાત કરી શકું છું. એ વિશે તમારે શું જાણવું છે?"
    )


# ── Verify phase ───────────────────────────────────────────────────────────────

def buildVerifyFirstReply(customer_name: str) -> str:
    return (
        f"{_first(customer_name)}, સુરક્ષા ખાતર ઓળખ ચકાસ્યા પછી જ હું ખાતાની વિગતો આપી શકું. "
        f"કૃપા કરીને તમારા બેંક ખાતાના છેલ્લા ૪ આંકડા જણાવો."
    )


def buildManagerNeedsVerifyReply(customer_name: str) -> str:
    return (
        f"ચોક્કસ {_first(customer_name)}, મેનેજર સાથે જોડતાં પહેલાં ઓળખ ચકાસવી જરૂરી છે. "
        f"કૃપા કરીને તમારા બેંક ખાતાના છેલ્લા ૪ આંકડા જણાવો."
    )


def buildForgotDigitsReply(customer_name: str) -> str:
    return (
        f"કોઈ વાંધો નહીં {_first(customer_name)}. તમે પાસબુક અથવા ચેકબુક પર ખાતા નંબર જોઈ શકો છો. "
        f"છેલ્લા ૪ આંકડા મળે તો જણાવો, નહીં તો નજીકની બ્રાન્ચની મુલાકાત લઈ શકો છો."
    )


def buildNoDigitsHeardReply(customer_name: str) -> str:
    return (
        f"{_first(customer_name)}, મને આંકડા સંભળાયા નહીં. "
        f"કૃપા કરીને તમારા બેંક ખાતાના છેલ્લા ૪ આંકડા એક પછી એક બોલો."
    )


def buildPartialDigitsReply(customer_name: str, count: int) -> str:
    gu = str(count).translate(str.maketrans("0123456789", "૦૧૨૩૪૫૬૭૮૯"))
    return f"{_first(customer_name)}, મને ફક્ત {gu} આંકડા મળ્યા. કૃપા કરીને પૂરા ૪ આંકડા જણાવો."


def buildIdentityThenAskDigitsReply(customer_name: str) -> str:
    return (
        f"{_first(customer_name)}, {AGENT_INTRO}. {NEVER_ASK_SECRETS}, "
        f"ફક્ત ઓળખ માટે ખાતાના છેલ્લા ૪ આંકડા જોઈએ. કૃપા કરીને તે જણાવો."
    )


# ── Consent phase ──────────────────────────────────────────────────────────────

def buildIdentityThenConsentReply(customer_name: str) -> str:
    return (
        f"{_first(customer_name)}, {AGENT_INTRO}. તમારા ખાતા અંગે એક મહત્વની માહિતી આપવી છે. "
        f"શું હું બે મિનિટ વાત કરી શકું?"
    )
