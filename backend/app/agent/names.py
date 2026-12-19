"""
How the agent addresses a customer in Gujarati speech.

Names are stored in Latin script, but a Gujarati sentence that says
"Hardikભાઈ" sounds wrong in TTS and looks wrong on screen. salute() returns the
first name in Gujarati script with the right honorific: ભાઈ or બેન.

Sources, in order: the account's own customerNameGu / gender fields, a table
of common first names, then the Latin name as a last resort.
"""

from __future__ import annotations

from functools import lru_cache

COMMON_FIRST_NAMES = {
    "hardik": "હાર્દિક", "pratik": "પ્રતિક", "amit": "અમિત", "vikram": "વિક્રમ",
    "sunil": "સુનીલ", "rahul": "રાહુલ", "raj": "રાજ", "ravi": "રવિ", "mehul": "મેહુલ",
    "nirav": "નીરવ", "jay": "જય", "kiran": "કિરણ", "priya": "પ્રિયા", "sunita": "સુનીતા",
    "meena": "મીના", "pooja": "પૂજા", "hetal": "હેતલ", "kinjal": "કિંજલ", "nisha": "નિશા",
    "rekha": "રેખા", "geeta": "ગીતા", "jyoti": "જ્યોતિ", "anita": "અનિતા", "sonal": "સોનલ",
}

FEMALE_FIRST_NAMES = {
    "priya", "meena", "sunita", "kavita", "pooja", "anita", "rekha", "geeta", "nisha",
    "ritu", "sonal", "hetal", "minal", "binal", "kinjal", "dhruti", "palak", "riddhi",
    "khushbu", "jyoti",
}


@lru_cache(maxsize=1)
def _seedIndex() -> dict[str, tuple[str, str]]:
    from app.tools.banking import SEED_ACCOUNTS

    index: dict[str, tuple[str, str]] = {}
    for acc in SEED_ACCOUNTS:
        latin = (acc.get("customerName") or "").split()
        if not latin:
            continue
        gu = (acc.get("customerNameGu") or "").split()
        index[latin[0].lower()] = (gu[0] if gu else "", acc.get("gender") or "")
    return index


def honorific(first_name: str, gender: str = "") -> str:
    gender = gender or _seedIndex().get(first_name.lower(), ("", ""))[1]
    if gender == "female" or (not gender and first_name.lower() in FEMALE_FIRST_NAMES):
        return "બેન"
    return "ભાઈ"


def gujaratiFirstName(name: str) -> str:
    parts = (name or "").split()
    if not parts:
        return ""
    first = parts[0]
    if not first.isascii():
        return first  # already Gujarati
    seeded = _seedIndex().get(first.lower(), ("", ""))[0]
    return seeded or COMMON_FIRST_NAMES.get(first.lower(), first)


def salute(name: str) -> str:
    """'Hardik Patel' → 'હાર્દિકભાઈ'. Unknown customers get a polite generic form."""
    parts = (name or "").split()
    if not parts or parts[0] in ("ગ્રાહક", "Customer"):
        return "ગ્રાહક મિત્ર"
    latin_first = parts[0]
    return f"{gujaratiFirstName(name)}{honorific(latin_first)}"


_GU_DOCS = {
    "aadhaar card": "આધાર કાર્ડ", "aadhaar": "આધાર કાર્ડ", "pan card": "પાન કાર્ડ",
    "passport size photo": "પાસપોર્ટ સાઇઝ ફોટો", "photo": "ફોટો",
}


def gujaratiPart(text: str) -> str:
    """'Rajesh Traders (રાજેશ ટ્રેડર્સ)' -> 'રાજેશ ટ્રેડર્સ', so TTS never reads English."""
    import re as _re
    m = _re.search(r"\(([^()]*[\u0A80-\u0AFF][^()]*)\)", text or "")
    return m.group(1).strip() if m else (text or "")


def gujaratiDocs(text: str) -> str:
    """'Aadhaar Card, PAN Card, Passport Size Photo' -> 'આધાર કાર્ડ, પાન કાર્ડ અને પાસપોર્ટ સાઇઝ ફોટો'."""
    parts = [p.strip() for p in (text or "").replace(" and ", ",").split(",") if p.strip()]
    out = [_GU_DOCS.get(p.lower(), p) for p in parts]
    if len(out) > 1:
        return ", ".join(out[:-1]) + " અને " + out[-1]
    return out[0] if out else ""
