"""VendorGate engine: an 8-stage pipeline that turns a vendor submission into
APPROVED / PENDING / REJECTED with every reason visible.

Severity ladder (what each finding does to the outcome):
  pass / info -> nothing
  warn        -> soft signal (3 or more together force a human look)
  review      -> needs an internal human (e.g. unsupported country)
  fix         -> vendor can fix it -> PENDING + message back to vendor
  reject      -> cannot proceed (e.g. already onboarded) -> REJECTED
  crit        -> looks suspicious -> REJECTED + escalated to compliance
"""
from __future__ import annotations

import re
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from types import SimpleNamespace

import db
import llm
import validators as V

MATCH, NEAR = 90, 80  # name-similarity thresholds

SEV_RANK = {"crit": 5, "reject": 4, "fix": 3, "review": 2, "warn": 1, "info": 0, "pass": 0}
SEV_WEIGHT = {"crit": 80, "reject": 60, "fix": 15, "review": 20, "warn": 5}

STAGES = [
    {"key": "intake", "name": "Intake and case linking", "desc": "Read the submission, assign a case reference, link resubmissions"},
    {"key": "completeness", "name": "Completeness", "desc": "Required fields and documents for this country"},
    {"key": "format", "name": "Format and checksum validation", "desc": "Tax ID, PAN, IBAN / IFSC / routing number, email"},
    {"key": "consistency", "name": "Cross-field consistency", "desc": "Country vs tax ID vs bank vs currency vs entity type"},
    {"key": "identity", "name": "Identity and document verification", "desc": "Bank holder vs legal name; documents vs form"},
    {"key": "risk", "name": "Risk screening", "desc": "Duplicates, look-alike names, bank-account reuse, demo watchlist"},
    {"key": "decision", "name": "Decision", "desc": "Apply the severity ladder, score risk, pick a status"},
    {"key": "comms", "name": "Communication", "desc": "Draft the vendor message and the reviewer summary"},
]

COUNTRIES = {
    "IN": dict(name="India", currency="INR", tax_label="GSTIN", scheme="ifsc",
               docs=["certificate_of_incorporation", "gst_certificate", "pan_card", "cancelled_cheque"]),
    "US": dict(name="United States", currency="USD", tax_label="EIN", scheme="routing",
               docs=["w9", "bank_letter"]),
    "GB": dict(name="United Kingdom", currency="GBP", tax_label="VAT number", scheme="iban",
               docs=["certificate_of_incorporation", "vat_certificate", "bank_letter"]),
    "DE": dict(name="Germany", currency="EUR", tax_label="VAT ID (USt-IdNr.)", scheme="iban",
               docs=["certificate_of_incorporation", "vat_certificate", "bank_letter"]),
}
BANK_CCY = {"IN": "INR", "US": "USD", "GB": "GBP", "DE": "EUR", "FR": "EUR", "NL": "EUR", "IE": "EUR", "ES": "EUR", "IT": "EUR", "AE": "AED"}
DOC_LABELS = {
    "certificate_of_incorporation": "certificate of incorporation", "gst_certificate": "GST registration certificate",
    "pan_card": "PAN card", "cancelled_cheque": "cancelled cheque", "w9": "IRS Form W-9",
    "bank_letter": "bank letter on bank letterhead", "vat_certificate": "VAT registration certificate",
    "trade_name_certificate": "trade-name registration",
}
BANK_DOCS = {"cancelled_cheque", "bank_letter"}
NO_INCORP = {"proprietorship", "individual"}
PAN_TYPE_FOR_ENTITY = {"company": "C", "llp": "F", "partnership": "F", "proprietorship": "P", "individual": "P", "trust": "T"}
SANCTIONED_COUNTRIES = {"KP", "IR", "SY", "CU"}                 # demo list, not a real screening source
WATCHLIST = ["Obsidian Arms Trading", "Volkov Heavy Industries", "Crimson Dawn Holdings"]  # fictional demo names

COMMON_REQUIRED = [
    ("legal_name", "legal company name"), ("country", "country of registration"), ("entity_type", "entity type"),
    ("contact_email", "contact email"), ("address.street", "street address"), ("address.city", "city"),
    ("address.postal_code", "postal code"), ("currency", "payment currency"),
    ("bank.bank_name", "bank name"), ("bank.account_holder", "bank account holder name"),
]


@dataclass
class Finding:
    code: str
    stage: str
    severity: str
    title: str
    detail: str = ""
    ask: str = ""   # vendor-facing request (only for 'fix' / 'reject')


def F(stage, code, sev, title, detail="", ask=""):
    return Finding(code, stage, sev, title, detail, ask)


def g(d, path, default=""):
    cur = d
    for p in path.split("."):
        if not isinstance(cur, dict):
            return default
        cur = cur.get(p)
        if cur is None:
            return default
    return cur if isinstance(cur, (dict, list)) else str(cur).strip()


def bank_key(sub) -> str:
    c = V.clean_id
    if g(sub, "bank.iban"):
        return "IBAN|" + c(g(sub, "bank.iban"))
    if g(sub, "bank.ifsc"):
        return f"IN|{c(g(sub, 'bank.ifsc'))}|{g(sub, 'bank.account_number').replace(' ', '')}"
    if g(sub, "bank.routing_number"):
        return f"US|{g(sub, 'bank.routing_number').replace(' ', '')}|{g(sub, 'bank.account_number').replace(' ', '')}"
    return ""


def vendor_record(sub, case_ref) -> dict:
    return {"legal_name": g(sub, "legal_name"), "country": g(sub, "country").upper(),
            "tax_id": V.clean_id(g(sub, "tax_id")), "bank_key": bank_key(sub), "case_ref": case_ref}


def _worst(findings) -> str:
    sev = max((f.severity for f in findings), key=lambda s: SEV_RANK[s], default="pass")
    return sev if SEV_RANK[sev] > 0 else "pass"


def _join(items):
    return ", ".join(items[:-1]) + " and " + items[-1] if len(items) > 1 else (items[0] if items else "")


# ==========================================================================
# Stage 1 - intake
# ==========================================================================
def s_intake(ctx):
    sub, out = ctx.sub, []
    ref = g(sub, "case_ref")
    if ref:
        prior = db.latest_run_for_case(ref)
        if prior:
            ctx.prior = prior
            n = sum(1 for f in prior["findings"] if SEV_RANK[f["severity"]] >= 2)
            out.append(F("intake", "RESUBMISSION", "info", f"Resubmission of case {ref}",
                         f"Linked to run #{prior['id']} (was {prior['status']} with {n} open issue(s)). Re-checking everything from scratch."))
        else:
            out.append(F("intake", "CASE_NOT_FOUND", "info", f"Case reference {ref} not found - treated as a new vendor"))
    else:
        ref = db.next_case_ref()
    ctx.case_ref = ref
    out.append(F("intake", "RECEIVED", "pass", f"Received submission from '{g(sub, 'legal_name') or 'unnamed vendor'}'",
                 f"Case reference {ref}"))
    return out


# ==========================================================================
# Stage 2 - completeness
# ==========================================================================
def s_completeness(ctx):
    sub, c, out = ctx.sub, ctx.country, []
    rules = COUNTRIES.get(c)
    need = list(COMMON_REQUIRED)
    if rules:
        need.append(("tax_id", rules["tax_label"]))
        need += {"ifsc": [("pan", "PAN"), ("bank.ifsc", "bank IFSC code"), ("bank.account_number", "bank account number")],
                 "routing": [("bank.routing_number", "bank routing number"), ("bank.account_number", "bank account number")],
                 "iban": [("bank.iban", "IBAN")]}[rules["scheme"]]
    else:
        need.append(("tax_id", "tax ID"))
    missing = 0
    for path, label in need:
        if not g(sub, path):
            missing += 1
            out.append(F("completeness", f"MISSING:{path}", "fix", f"Missing: {label}", ask=f"Please provide your {label}."))
    if rules:
        have = {d.get("type") for d in (sub.get("documents") or []) if isinstance(d, dict)}
        for dt in rules["docs"]:
            if dt == "certificate_of_incorporation" and g(sub, "entity_type").lower() in NO_INCORP:
                continue
            if dt not in have:
                missing += 1
                out.append(F("completeness", f"MISSING_DOC:{dt}", "fix", f"Missing document: {DOC_LABELS[dt]}",
                             ask=f"Please upload your {DOC_LABELS[dt]}."))
    if not missing:
        out.append(F("completeness", "COMPLETE", "pass", "All required fields and documents are present"))
    return out


# ==========================================================================
# Stage 3 - format & checksum
# ==========================================================================
def s_format(ctx):
    sub, c, out = ctx.sub, ctx.country, []
    rules = COUNTRIES.get(c)
    if c and not rules:
        out.append(F("format", "UNSUPPORTED_COUNTRY", "review", f"No automated rules for country '{c}'",
                     "Routed to a procurement analyst for manual verification."))
        return out
    if not rules:
        return out
    tid, label = g(sub, "tax_id"), rules["tax_label"]
    if tid:
        r = V.check_tax_id(c, tid)
        ctx.gstin_pan = r.get("pan", "")
        if r["ok"]:
            ctx.tax_country = c
            out.append(F("format", "TAX_OK", "pass", f"{label} format and checksum valid", V.clean_id(tid)))
        else:
            others = [x for x in V.detect_tax_countries(tid) if x != c]
            if others:
                ctx.tax_country = others[0]
                oname = COUNTRIES[others[0]]["name"]
                out.append(F("format", "TAX_COUNTRY_MISMATCH", "fix", f"Tax ID has a {oname} format, but vendor claims {rules['name']}",
                             f"'{tid}' is a valid-looking {oname} identifier; expected a {label}.",
                             f"The tax ID you gave ('{tid}') has the format of a {oname} tax number, but your company is registered in {rules['name']}. Please send your {label}."))
            else:
                out.append(F("format", "TAX_FORMAT", "fix", f"{label} is invalid", "; ".join(r["problems"]),
                             f"The {label} '{tid}' did not validate ({'; '.join(r['problems'])}). Please re-check and resend it."))
    if c == "IN" and g(sub, "pan"):
        p = V.check_pan(g(sub, "pan"))
        ctx.pan_code = p.get("entity_code", "")
        out.append(F("format", "PAN_OK", "pass", "PAN format valid", V.clean_id(g(sub, "pan"))) if p["ok"] else
                   F("format", "PAN_FORMAT", "fix", "PAN is invalid", "; ".join(p["problems"]),
                     f"The PAN '{g(sub, 'pan')}' is not valid ({p['problems'][0]}). Please re-check it."))
    scheme = rules["scheme"]
    if scheme == "ifsc":
        if g(sub, "bank.ifsc"):
            r = V.check_ifsc(g(sub, "bank.ifsc"))
            out.append(F("format", "IFSC_OK", "pass", "IFSC format valid") if r["ok"] else
                       F("format", "IFSC_FORMAT", "fix", "IFSC is invalid", r["problems"][0], f"The IFSC '{g(sub, 'bank.ifsc')}' is not valid. Please re-check it."))
            if r["ok"]:
                ctx.bank_country = "IN"
        if g(sub, "bank.account_number"):
            r = V.check_in_account(g(sub, "bank.account_number"))
            if not r["ok"]:
                out.append(F("format", "ACCT_FORMAT", "fix", "Bank account number is invalid", r["problems"][0], "Please re-check your bank account number."))
    elif scheme == "routing":
        if g(sub, "bank.routing_number"):
            r = V.check_us_routing(g(sub, "bank.routing_number"))
            out.append(F("format", "ROUTING_OK", "pass", "Routing number checksum valid") if r["ok"] else
                       F("format", "ROUTING_FORMAT", "fix", "Routing number is invalid", r["problems"][0], f"The routing number '{g(sub, 'bank.routing_number')}' did not validate ({r['problems'][0]})."))
            if r["ok"]:
                ctx.bank_country = "US"
        if g(sub, "bank.account_number"):
            r = V.check_us_account(g(sub, "bank.account_number"))
            if not r["ok"]:
                out.append(F("format", "ACCT_FORMAT", "fix", "Bank account number is invalid", r["problems"][0], "Please re-check your bank account number."))
    else:
        if g(sub, "bank.iban"):
            r = V.check_iban(g(sub, "bank.iban"))
            if r["ok"]:
                ctx.bank_country = r["country"]
                out.append(F("format", "IBAN_OK", "pass", "IBAN structure and mod-97 checksum valid", r["normalized"]))
            else:
                out.append(F("format", "IBAN_FORMAT", "fix", "IBAN is invalid", "; ".join(r["problems"]),
                             f"The IBAN '{g(sub, 'bank.iban')}' did not validate ({'; '.join(r['problems'])}). Please re-check it."))
    em = g(sub, "contact_email")
    if em and not V.EMAIL_RE.match(em):
        out.append(F("format", "EMAIL_FORMAT", "fix", "Contact email is not a valid address", ask=f"The contact email '{em}' does not look valid. Please send a working address."))
    return out


# ==========================================================================
# Stage 4 - cross-field consistency
# ==========================================================================
def s_consistency(ctx):
    sub, c, out = ctx.sub, ctx.country, []
    bc = getattr(ctx, "bank_country", "")
    if c and bc:
        if bc != c:
            why = g(sub, "bank.country_reason")
            cn = COUNTRIES.get(c, {}).get("name", c)
            bn = COUNTRIES.get(bc, {}).get("name", bc)
            if why:
                out.append(F("consistency", "FOREIGN_BANK_EXPLAINED", "warn", f"Bank is in {bn}, vendor is in {cn} (explained)", f"Vendor says: {why}"))
            else:
                out.append(F("consistency", "FOREIGN_BANK", "fix", f"Bank account is in {bn} but vendor is registered in {cn}",
                             "No business reason given. Cross-border payouts are a common fraud pattern.",
                             f"Your bank account is in {bn} but your company is registered in {cn}. Please tell us why (for example a regional treasury account) and attach a bank letter confirming the account."))
        else:
            out.append(F("consistency", "BANK_COUNTRY_OK", "pass", "Bank country matches vendor country"))
    ccy, exp = g(sub, "currency").upper(), BANK_CCY.get(bc)
    if ccy and exp and ccy != exp:
        out.append(F("consistency", "CURRENCY_MISMATCH", "warn", f"Payment currency {ccy} differs from the bank's usual currency {exp}"))
    ac = g(sub, "address.country").upper()
    if ac and c and ac != c:
        out.append(F("consistency", "ADDRESS_COUNTRY", "warn", f"Address country {ac} differs from registration country {c}"))
    signals = {x for x in (c, getattr(ctx, "tax_country", ""), bc, ac) if x}
    if len(signals) >= 3:
        out.append(F("consistency", "GEO_INCONSISTENT", "crit", f"Three different countries in one submission ({', '.join(sorted(signals))})",
                     "Registration, tax ID, bank and address point to different jurisdictions."))
    if c == "IN":
        gp, pan = getattr(ctx, "gstin_pan", ""), V.clean_id(g(sub, "pan"))
        if gp and pan:
            if gp == pan:
                out.append(F("consistency", "PAN_GSTIN_OK", "pass", "PAN matches the PAN embedded in the GSTIN"))
            else:
                out.append(F("consistency", "PAN_GSTIN_MISMATCH", "fix", "PAN does not match the PAN inside the GSTIN", f"PAN {pan} vs GSTIN-embedded {gp}",
                             f"The PAN you gave ({pan}) does not match the PAN inside your GSTIN ({gp}). Please confirm which is correct."))
        code, ent = getattr(ctx, "pan_code", ""), g(sub, "entity_type").lower()
        if code and ent in PAN_TYPE_FOR_ENTITY:
            if PAN_TYPE_FOR_ENTITY[ent] == code:
                out.append(F("consistency", "ENTITY_PAN_OK", "pass", f"PAN holder type ({V.PAN_ENTITY_CODE.get(code)}) fits entity type '{ent}'"))
            else:
                out.append(F("consistency", "ENTITY_PAN_MISMATCH", "fix", f"Entity type '{ent}' does not fit the PAN (type {V.PAN_ENTITY_CODE.get(code, code)})",
                             ask=f"You declared the entity type '{ent}', but your PAN indicates a different holder type. Please confirm your entity type."))
    return out


# ==========================================================================
# Stage 5 - identity & documents
# ==========================================================================
def _doc_of(sub, t):
    return next((d for d in (sub.get("documents") or []) if isinstance(d, dict) and d.get("type") == t), None)


def s_identity(ctx):
    sub, out = ctx.sub, []
    legal, trade, owner = g(sub, "legal_name"), g(sub, "trading_name"), g(sub, "owner_name")
    holder, ent = g(sub, "bank.account_holder"), g(sub, "entity_type").lower()
    if legal and holder:
        s_legal = V.name_similarity(legal, holder)
        s_trade = V.name_similarity(trade, holder) if trade else 0
        s_owner = V.name_similarity(owner, holder) if owner and ent in NO_INCORP else 0
        if s_legal >= MATCH:
            out.append(F("identity", "NAME_MATCH", "pass", "Bank account holder matches the legal name", f"'{holder}' vs '{legal}' = {s_legal}%"))
        elif s_owner >= MATCH:
            out.append(F("identity", "NAME_OWNER", "pass", "Account is held by the sole proprietor named on the submission", f"'{holder}' vs owner '{owner}' = {s_owner}%"))
        elif s_trade >= MATCH:
            proof = _doc_of(sub, "trade_name_certificate")
            if proof and V.name_similarity(g(proof, "extracted.legal_name"), legal) >= MATCH:
                out.append(F("identity", "TRADE_NAME_PROVEN", "pass", "Holder name is a registered trading name of the vendor", f"'{holder}' = trading name; certificate links it to '{legal}'"))
            else:
                out.append(F("identity", "TRADE_NAME_UNPROVEN", "fix", "Bank holder is a declared trading name, but there is no proof",
                             f"'{holder}' matches trading name '{trade}' ({s_trade}%) but differs from legal name '{legal}' ({s_legal}%).",
                             f"Your bank account is held as '{holder}', which differs from your registered name '{legal}'. Please upload a trade-name registration (or a bank/CA letter) linking the two names."))
        elif max(s_legal, s_trade) >= NEAR:
            out.append(F("identity", "NAME_NEAR_MATCH", "fix", "Bank holder name is close to, but not the same as, the legal name",
                         f"'{holder}' vs '{legal}' = {s_legal}% (needs {MATCH}%).",
                         f"The bank account holder '{holder}' is close to, but not identical to, '{legal}'. Please send a bank letter confirming the exact account holder name."))
        else:
            out.append(F("identity", "NAME_MISMATCH", "crit", "Bank account belongs to a different name than the vendor",
                         f"'{holder}' vs '{legal}' = {s_legal}%; no trading-name or owner explanation. Paying a third-party account is a classic payment-fraud pattern."))
    # --- documents vs form
    docs = [d for d in (sub.get("documents") or []) if isinstance(d, dict)]
    problems = 0
    for d in docs:
        t, label = d.get("type", "?"), DOC_LABELS.get(d.get("type"), d.get("type", "document"))
        det = d.get("detected_type") or t
        ex = d.get("extracted") or {}
        if det != t:
            problems += 1
            out.append(F("identity", f"WRONG_DOC:{t}", "fix", f"File uploaded as '{label}' looks like a {DOC_LABELS.get(det, det.replace('_', ' '))}",
                         f"Document classifier detected '{det}' for the file labelled '{t}'.",
                         f"The file you uploaded as your {label} appears to be a {DOC_LABELS.get(det, det.replace('_', ' '))}. Please upload the correct {label}."))
            continue
        if t in BANK_DOCS:
            if ex.get("account_holder") and V.name_similarity(ex["account_holder"], holder) < MATCH:
                problems += 1
                out.append(F("identity", f"DOC_HOLDER_MISMATCH:{t}", "fix", f"Account holder on the {label} differs from the form",
                             f"'{ex['account_holder']}' vs '{holder}'", f"The account holder on your {label} ('{ex['account_holder']}') differs from the form ('{holder}'). Please correct one of them."))
            acct = re.sub(r"\D", "", g(sub, "bank.account_number") or g(sub, "bank.iban"))
            if ex.get("account_number") and acct and re.sub(r"\D", "", str(ex["account_number"]))[-4:] != acct[-4:]:
                problems += 1
                out.append(F("identity", f"DOC_ACCOUNT_MISMATCH:{t}", "fix", f"Account number on the {label} differs from the form",
                             ask=f"The account number on your {label} does not match the number on the form. Please check both."))
        else:
            if ex.get("legal_name") and legal and V.name_similarity(ex["legal_name"], legal) < 85:
                problems += 1
                out.append(F("identity", f"DOC_NAME_MISMATCH:{t}", "fix", f"Company name on the {label} differs from the form",
                             f"'{ex['legal_name']}' vs '{legal}'", f"The company name on your {label} ('{ex['legal_name']}') does not match your submission ('{legal}'). Please send the right document or correct the form."))
            if ex.get("tax_id") and g(sub, "tax_id") and V.clean_id(ex["tax_id"]) != V.clean_id(g(sub, "tax_id")):
                problems += 1
                out.append(F("identity", f"DOC_TAXID_MISMATCH:{t}", "fix", f"Tax ID on the {label} differs from the form",
                             f"{V.clean_id(ex['tax_id'])} vs {V.clean_id(g(sub, 'tax_id'))}", f"The tax ID on your {label} does not match the one on the form. Please confirm the correct number."))
    if docs and not problems:
        out.append(F("identity", "DOCS_OK", "pass", f"{len(docs)} document(s) are consistent with the form"))
    return out


# ==========================================================================
# Stage 6 - risk screening
# ==========================================================================
def s_risk(ctx):
    sub, out = ctx.sub, []
    legal, c = g(sub, "legal_name"), ctx.country
    tid, bk = V.clean_id(g(sub, "tax_id")), bank_key(sub)
    hit = False
    for v in db.vendors():
        sim = V.name_similarity(legal, v["legal_name"]) if legal else 0
        same_tax = bool(tid) and tid == v["tax_id"]
        same_bank = bool(bk) and bk == v["bank_key"]
        if same_tax and sim >= 85:
            hit = True
            out.append(F("risk", "DUPLICATE_VENDOR", "reject", f"Already onboarded as {v['vendor_code']} ({v['legal_name']})",
                         "Same tax ID and a matching name. Use the change-request process instead of onboarding again.",
                         f"{g(sub, 'legal_name')} is already registered as one of our vendors. To change details, please use the vendor change-request process."))
        elif same_tax:
            hit = True
            out.append(F("risk", "TAXID_NAME_CONFLICT", "crit", f"Tax ID already belongs to a different vendor name ({v['legal_name']})",
                         f"{tid} is registered to '{v['legal_name']}', but this submission says '{legal}'."))
        elif same_bank:
            hit = True
            out.append(F("risk", "BANK_COLLISION", "crit", f"Bank account is already registered to a different vendor ({v['legal_name']})",
                         f"Same account as {v['vendor_code']} but different company and tax ID. This is the classic bank-detail hijack pattern."))
        if sim >= 88 and not same_tax:
            hit = True
            out.append(F("risk", "LOOKALIKE_NAME", "warn", f"Name is almost identical to existing vendor '{v['legal_name']}' ({sim}%)",
                         "Look-alike names are used to impersonate real vendors."))
    if V.has_mixed_script(legal):
        hit = True
        out.append(F("risk", "HOMOGLYPH", "crit", "Company name contains look-alike non-Latin characters", "e.g. a Cyrillic 'e' that looks like a Latin 'e'."))
    if not hit:
        out.append(F("risk", "NO_DUPLICATE", "pass", "No duplicate, look-alike, or reused bank account found"))
    names = [x for x in (legal, g(sub, "trading_name"), g(sub, "owner_name")) if x]
    hits = [n for n in WATCHLIST if max((V.name_similarity(x, n) for x in names), default=0) >= 88]
    countries = {x for x in (c, g(sub, "address.country").upper(), getattr(ctx, "bank_country", "")) if x} & SANCTIONED_COUNTRIES
    if hits or countries:
        out.append(F("risk", "SANCTIONS", "crit", "Matches the (demo) sanctions screening list",
                     f"name match: {hits or 'none'}; restricted country: {sorted(countries) or 'none'}. Demo data only, not real screening."))
    else:
        out.append(F("risk", "SANCTIONS_CLEAR", "pass", "Clear on the demo sanctions list"))
    dom = g(sub, "contact_email").split("@")[-1].lower()
    if dom in V.FREE_EMAIL_DOMAINS and g(sub, "entity_type").lower() not in NO_INCORP:
        out.append(F("risk", "FREE_EMAIL", "warn", f"Company contact uses a free email domain ({dom})"))
    return out


CHECKS = [s_intake, s_completeness, s_format, s_consistency, s_identity, s_risk]


# ==========================================================================
# Decision
# ==========================================================================
def decide(findings):
    by = lambda *s: [f for f in findings if f.severity in s]
    crit, rej, fix, rev, warn = by("crit"), by("reject"), by("fix"), by("review"), by("warn")
    extra = []
    if len(warn) >= 3 and not (crit or rej or fix or rev):
        extra.append(F("decision", "MANY_WARNINGS", "review", f"{len(warn)} soft warnings together need a human look"))
        rev = extra
    score = min(100, sum(SEV_WEIGHT.get(f.severity, 0) for f in findings + extra))
    level = "low" if score < 20 else "medium" if score < 50 else "high"
    if crit:
        status, escalate = "REJECTED", True
        headline = "Rejected and escalated to compliance"
        nxt = "Escalate to the compliance team. Do not create the vendor or release payment."
    elif rej:
        status, escalate = "REJECTED", False
        headline = "Rejected: " + rej[0].title
        nxt = "Close the case and point the vendor to the change-request process."
    elif fix or rev:
        status, escalate = "PENDING", False
        headline = f"Pending: {len(fix)} item(s) needed from the vendor" if fix else "Pending: internal review needed"
        nxt = "Message sent to the vendor; waiting for their reply." if fix else "Assign to a procurement analyst for manual review."
    else:
        status, escalate = "APPROVED", False
        headline = "Approved: all checks passed" + (f" ({len(warn)} minor warning(s) noted)" if warn else "")
        nxt = "Create the vendor in the ERP and release for payment."
    ordered = sorted(crit + rej + fix + rev + warn, key=lambda f: -SEV_RANK[f.severity])
    reasons = [f"{f.title}" + (f" - {f.detail}" if f.detail else "") for f in ordered]
    passed = sum(1 for f in findings if f.severity == "pass")
    return {"status": status, "escalate": escalate, "headline": headline, "risk_score": score, "risk_level": level,
            "reasons": reasons, "passed_checks": passed, "next_action": nxt, "extra": [asdict(e) for e in extra]}


def make_diff(prior, findings):
    openish = lambda fs: {f["code"]: f["title"] for f in fs if SEV_RANK[f["severity"]] >= 2}
    before, now = openish(prior["findings"]), openish([asdict(f) for f in findings])
    pick = lambda keys, src: [{"code": k, "title": src[k]} for k in keys]
    return {"prior_run_id": prior["id"], "prior_status": prior["status"],
            "resolved": pick([k for k in before if k not in now], before),
            "still_open": pick([k for k in before if k in now], now),
            "new": pick([k for k in now if k not in before], now)}


# ==========================================================================
# Pipeline (generator -> lets the UI render each stage live)
# ==========================================================================
def run_pipeline(sub: dict, use_llm: bool = True, source: str = "manual"):
    t_start = time.perf_counter()
    ctx = SimpleNamespace(sub=sub, prior=None, case_ref="", country=g(sub, "country").upper(),
                          bank_country="", tax_country="", gstin_pan="", pan_code="")
    findings: list[Finding] = []
    stage_log = []
    for meta, fn in zip(STAGES[:6], CHECKS):
        yield {"type": "stage_start", "stage": meta}
        t = time.perf_counter()
        try:
            fs = fn(ctx)
        except Exception as e:  # a bug in one check must not crash the run
            fs = [F(meta["key"], "STAGE_ERROR", "review", f"'{meta['name']}' failed unexpectedly", repr(e))]
        ms = round((time.perf_counter() - t) * 1000, 1)
        findings += fs
        rec = {"key": meta["key"], "name": meta["name"], "desc": meta["desc"], "status": _worst(fs), "ms": ms, "findings": [asdict(f) for f in fs]}
        stage_log.append(rec)
        yield {"type": "stage_done", "stage": meta, **rec}

    # ---- decision
    meta = STAGES[6]
    yield {"type": "stage_start", "stage": meta}
    decision = decide(findings)
    findings += [Finding(**e) for e in decision.pop("extra")]
    diff = make_diff(ctx.prior, findings) if ctx.prior else None
    st = {"APPROVED": "pass", "PENDING": "fix", "REJECTED": "crit" if decision["escalate"] else "reject"}[decision["status"]]
    dfind = [F("decision", "DECISION", st, decision["headline"], f"Risk {decision['risk_level']} ({decision['risk_score']}/100). {decision['passed_checks']} check(s) passed. Next: {decision['next_action']}")]
    rec = {"key": "decision", "name": meta["name"], "desc": meta["desc"], "status": st, "ms": 0.1, "findings": [asdict(f) for f in dfind]}
    stage_log.append(rec)
    yield {"type": "stage_done", "stage": meta, **rec}

    # ---- communication
    meta = STAGES[7]
    yield {"type": "stage_start", "stage": meta}
    asks = [f.ask for f in findings if f.severity in ("fix", "reject") and f.ask]
    cctx = {"vendor_name": g(sub, "legal_name") or "your company", "contact_name": g(sub, "contact_name"), "case_ref": ctx.case_ref,
            "status": decision["status"], "escalate": decision["escalate"], "asks": asks, "reasons": decision["reasons"],
            "risk_score": decision["risk_score"], "risk_level": decision["risk_level"], "country": ctx.country, "next_action": decision["next_action"],
            "resolved": [x["title"] for x in diff["resolved"]] if diff else []}
    t = time.perf_counter()
    comms = llm.build_comms(cctx, use_llm=use_llm)
    ms = round((time.perf_counter() - t) * 1000, 1)
    who = "written by AI" if comms["vendor_email_source"] == "llm" else "fallback text"
    cfind = [F("comms", "COMMS", "pass", f"Vendor message and reviewer summary drafted ({who})", comms.get("note", ""))]
    rec = {"key": "comms", "name": meta["name"], "desc": meta["desc"], "status": "pass", "ms": ms, "findings": [asdict(f) for f in cfind]}
    stage_log.append(rec)
    yield {"type": "stage_done", "stage": meta, **rec}

    # ---- persist
    duration = round((time.perf_counter() - t_start) * 1000)
    decision["resubmission"] = bool(ctx.prior)
    run_id = db.insert_run({
        "case_ref": ctx.case_ref, "created_at": db.now(), "vendor_name": g(sub, "legal_name"), "country": ctx.country,
        "status": decision["status"], "final_status": decision["status"], "risk_score": decision["risk_score"],
        "risk_level": decision["risk_level"], "escalate": int(decision["escalate"]), "duration_ms": duration,
        "previous_run_id": ctx.prior["id"] if ctx.prior else None, "source": source,
        "submission": sub, "findings": [asdict(f) for f in findings], "stages": stage_log,
        "decision": decision, "comms": comms, "diff": diff,
    })
    db.audit(run_id, "system", "run_started", f"source={source}, case={ctx.case_ref}")
    for s in stage_log:
        issues = [f for f in s["findings"] if SEV_RANK[f["severity"]] >= 1]
        db.audit(run_id, "system", f"stage:{s['key']}", f"{s['status']}; {len(s['findings'])} finding(s)" + ("; " + "; ".join(f["title"] for f in issues) if issues else ""))
    if comms["source"].startswith("llm"):
        db.audit(run_id, "system", "llm_used", comms["source"])
    code = None
    if decision["status"] == "APPROVED":
        code = db.add_vendor(vendor_record(sub, ctx.case_ref))
        db.audit(run_id, "system", "vendor_created", f"vendor code {code}")
    db.audit(run_id, "system", f"decision:{decision['status']}", decision["headline"])
    yield {"type": "final", "run_id": run_id, "case_ref": ctx.case_ref, "decision": decision, "comms": comms, "diff": diff,
           "stages": stage_log, "duration_ms": duration, "vendor_code": code}
