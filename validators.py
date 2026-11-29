"""Deterministic validators.

Design rule: anything that has an exact right answer (formats, checksums,
name similarity thresholds) is plain code. The LLM is never asked to decide
these, so results are repeatable and explainable.
"""
from __future__ import annotations

import re
import unicodedata

# --------------------------------------------------------------------------
# Fuzzy matching (uses rapidfuzz if installed, otherwise difflib)
# --------------------------------------------------------------------------
try:
    from rapidfuzz import fuzz as _fuzz

    def _ratio(a: str, b: str) -> float:
        return float(_fuzz.ratio(a, b))

    def _token_sort(a: str, b: str) -> float:
        return float(_fuzz.token_sort_ratio(a, b))

except Exception:  # keeps the app runnable with zero extra installs
    from difflib import SequenceMatcher

    def _ratio(a: str, b: str) -> float:
        return 100.0 * SequenceMatcher(None, a, b).ratio()

    def _token_sort(a: str, b: str) -> float:
        return _ratio(" ".join(sorted(a.split())), " ".join(sorted(b.split())))


LEGAL_SUFFIXES = {
    "pvt", "private", "ltd", "limited", "llp", "llc", "inc", "incorporated",
    "corp", "corporation", "co", "company", "gmbh", "ag", "plc", "lp", "pte",
    "sa", "srl", "bv", "fzc", "fze", "opc",
}

# Cyrillic/Greek letters that look like Latin ones (classic look-alike trick)
CONFUSABLES = {
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "у": "y", "х": "x",
    "і": "i", "ѕ": "s", "ј": "j", "ο": "o", "α": "a", "ρ": "p", "ν": "v",
}


def has_mixed_script(name: str) -> bool:
    """True if a name contains look-alike non-Latin letters."""
    return any(ch in CONFUSABLES for ch in (name or "").lower())


def normalize_name(name: str) -> str:
    s = (name or "").lower()
    s = "".join(CONFUSABLES.get(ch, ch) for ch in s)
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.replace("&", " and ")
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    return " ".join(t for t in s.split() if t not in LEGAL_SUFFIXES)


def name_similarity(a: str, b: str) -> float:
    """0-100. Ignores case, punctuation, legal suffixes (Pvt Ltd, LLC...)
    and word order. 'Sharma' vs 'Sharma Enterprises' is deliberately NOT a
    100 match (we avoid subset matching, which hides real mismatches)."""
    na, nb = normalize_name(a), normalize_name(b)
    if not na or not nb:
        return 0.0
    return round(max(_ratio(na, nb), _token_sort(na, nb)), 1)


# --------------------------------------------------------------------------
# Tax IDs
# --------------------------------------------------------------------------
_B36 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
GSTIN_RE = re.compile(r"^(\d{2})([A-Z]{5}\d{4}[A-Z])([1-9A-Z])Z([0-9A-Z])$")
PAN_RE = re.compile(r"^[A-Z]{5}\d{4}[A-Z]$")
EIN_RE = re.compile(r"^\d{2}-?\d{7}$")
GB_VAT_RE = re.compile(r"^GB(\d{9}|\d{12})$")
DE_VAT_RE = re.compile(r"^DE\d{9}$")

PAN_ENTITY_CODE = {  # 4th character of a PAN encodes the holder type
    "C": "company", "F": "firm / LLP", "P": "individual", "H": "HUF",
    "A": "AOP", "T": "trust", "B": "BOI", "L": "local authority",
    "J": "juridical person", "G": "government",
}


def clean_id(value: str) -> str:
    return re.sub(r"\s+", "", (value or "")).upper()


def gstin_check_char(first14: str) -> str:
    total = 0
    for i, ch in enumerate(first14):
        p = _B36.index(ch) * (1 if i % 2 == 0 else 2)
        total += p // 36 + p % 36
    return _B36[(36 - total % 36) % 36]


def make_gstin(state_code: str, pan: str, entity_no: str = "1") -> str:
    """Build a structurally valid GSTIN (used for test data only)."""
    first14 = f"{state_code}{pan}{entity_no}Z"
    return first14 + gstin_check_char(first14)


def check_pan(pan: str) -> dict:
    p = clean_id(pan)
    if not PAN_RE.match(p):
        return {"ok": False, "problems": ["PAN must look like AAAAA9999A (5 letters, 4 digits, 1 letter)"]}
    return {"ok": True, "problems": [], "entity_code": p[3], "pan": p}


def check_tax_id(country: str, tax_id: str) -> dict:
    """Returns {ok, problems[], pan?}. Format + checksum where one exists."""
    t = clean_id(tax_id)
    problems: list[str] = []
    out: dict = {"ok": False, "problems": problems, "normalized": t}
    if country == "IN":
        m = GSTIN_RE.match(t)
        if not m:
            problems.append("GSTIN must be 15 characters: 2-digit state code, PAN, entity number, 'Z', check digit")
            return out
        out["pan"] = m.group(2)
        if not (1 <= int(m.group(1)) <= 38):
            problems.append(f"state code {m.group(1)} is not a valid Indian state code")
        if gstin_check_char(t[:14]) != t[14]:
            problems.append("check digit is wrong (likely a typo)")
    elif country == "US":
        if not EIN_RE.match(t):
            problems.append("EIN must look like 12-3456789")
    elif country == "GB":
        if not GB_VAT_RE.match(t):
            problems.append("UK VAT number must be GB followed by 9 or 12 digits")
    elif country == "DE":
        if not DE_VAT_RE.match(t):
            problems.append("German VAT ID must be DE followed by 9 digits")
    else:
        problems.append(f"no tax-ID rules configured for country {country}")
    out["ok"] = not problems
    return out


def detect_tax_countries(tax_id: str) -> list[str]:
    """Which countries' tax-ID *formats* does this string fit? (format only)"""
    t = clean_id(tax_id)
    hits = []
    if GSTIN_RE.match(t):
        hits.append("IN")
    if EIN_RE.match(t):
        hits.append("US")
    if GB_VAT_RE.match(t):
        hits.append("GB")
    if DE_VAT_RE.match(t):
        hits.append("DE")
    return hits


# --------------------------------------------------------------------------
# Bank identifiers
# --------------------------------------------------------------------------
IBAN_LENGTH = {"GB": 22, "DE": 22, "FR": 27, "NL": 18, "IE": 22, "ES": 24, "IT": 27, "AE": 23}


def iban_mod97_ok(iban: str) -> bool:
    s = iban[4:] + iban[:4]
    return int("".join(str(int(c, 36)) for c in s)) % 97 == 1


def make_iban(country: str, bban: str) -> str:
    """Build a valid IBAN (used for test data only)."""
    digits = "".join(str(int(c, 36)) for c in bban + country + "00")
    return f"{country}{98 - int(digits) % 97:02d}{bban}"


def check_iban(iban: str) -> dict:
    s = clean_id(iban)
    problems = []
    if not re.match(r"^[A-Z]{2}\d{2}[A-Z0-9]{11,30}$", s):
        return {"ok": False, "problems": ["IBAN structure is invalid"], "country": s[:2], "normalized": s}
    cc = s[:2]
    if cc in IBAN_LENGTH and len(s) != IBAN_LENGTH[cc]:
        problems.append(f"IBAN for {cc} must be {IBAN_LENGTH[cc]} characters (got {len(s)})")
    if not problems and not iban_mod97_ok(s):
        problems.append("IBAN checksum (mod-97) failed (likely a typo)")
    return {"ok": not problems, "problems": problems, "country": cc, "normalized": s}


def check_ifsc(ifsc: str) -> dict:
    s = clean_id(ifsc)
    ok = bool(re.match(r"^[A-Z]{4}0[A-Z0-9]{6}$", s))
    return {"ok": ok, "problems": [] if ok else ["IFSC must be 11 characters: 4 letters, '0', 6 letters/digits"], "normalized": s}


def check_in_account(acct: str) -> dict:
    s = re.sub(r"\s+", "", acct or "")
    ok = bool(re.match(r"^\d{9,18}$", s))
    return {"ok": ok, "problems": [] if ok else ["Indian account numbers are 9-18 digits"], "normalized": s}


def check_us_routing(routing: str) -> dict:
    s = re.sub(r"\s+", "", routing or "")
    if not re.match(r"^\d{9}$", s):
        return {"ok": False, "problems": ["ABA routing number must be 9 digits"], "normalized": s}
    d = [int(c) for c in s]
    total = 3 * (d[0] + d[3] + d[6]) + 7 * (d[1] + d[4] + d[7]) + (d[2] + d[5] + d[8])
    ok = total % 10 == 0
    return {"ok": ok, "problems": [] if ok else ["routing number checksum failed (likely a typo)"], "normalized": s}


def check_us_account(acct: str) -> dict:
    s = re.sub(r"\s+", "", acct or "")
    ok = bool(re.match(r"^\d{4,17}$", s))
    return {"ok": ok, "problems": [] if ok else ["US account numbers are 4-17 digits"], "normalized": s}


EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")
FREE_EMAIL_DOMAINS = {"gmail.com", "yahoo.com", "outlook.com", "hotmail.com", "proton.me", "protonmail.com", "rediffmail.com"}
