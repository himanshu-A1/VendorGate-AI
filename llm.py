"""Message drafting: the AI writes the vendor message; code keeps it safe.

How it works
  1. Code decides the outcome (engine.py). The AI never decides anything.
  2. The AI is handed ONLY the facts it needs and writes the vendor email from scratch
     (no fixed template). It writes the reviewer summary in a separate call.
  3. Code checks every AI draft (case reference present, no forbidden wording, no
     invented links/contacts, every requested item covered, sensible length).
  4. If a draft fails the checks, the AI gets the exact problems and rewrites it ONCE.
  5. Only if the AI is unavailable or fails twice does a plain fallback text appear,
     and the UI labels it clearly as fallback.

Information minimisation: for suspicious (escalated) cases the AI is given NO reasons
and NO details at all, only the vendor name, case reference and "unable to proceed".
It cannot leak what it was never told.

Providers (auto-detected from env vars): ANTHROPIC_API_KEY, GEMINI_API_KEY, OPENAI_API_KEY.
Override the model with LLM_MODEL.
"""
from __future__ import annotations

import json
import os
import re
import urllib.request

DEFAULT_MODELS = {"anthropic": "claude-sonnet-5-5", "gemini": "gemini-3.1-flash-lite", "openai": "gpt-4o-mini"}
COMPANY = "Procurement Team"
MAX_WORDS = 220

FORBIDDEN_ALWAYS = ("fraud", "suspicious", "sanction", "watchlist", "blacklist", "scam", "risk score")
FORBIDDEN_ESCALATED = ("escalat", "compliance", "screening", "bank account", "already registered", "another vendor",
                       "look-alike", "lookalike", "similar name", "risk", "investigat", "flagged", "review", "check")

SYSTEM_EMAIL = """You write vendor-onboarding emails for a company's procurement team.
Goal: the vendor understands in 30 seconds what happened and exactly what to do next.

Rules:
- Use ONLY facts in the JSON. Never invent deadlines, links, phone numbers, email addresses, fees or policies.
- Greet by contact_name if given, otherwise "Hello,". Sign off exactly as "Procurement Team".
- Plain, warm, professional English. Short sentences. No jargon. Never blame or accuse.
- If items_needed exist: list each as a numbered item with one clear action, keeping the specific values,
  document names and formats mentioned. Do not add items and do not drop any.
- Mention the case_ref exactly as given and ask them to quote it when replying or resubmitting.
- If resolved_since_last_time exists, thank them briefly for fixing those items.
- If outcome is NOT_ABLE_TO_PROCEED: say only that we are unable to complete onboarding at this time. Give no reason,
  no detail, and do not mention reviews, checks, screening, risk or compliance. Invite them to contact their
  usual procurement contact if they think this is a mistake.
- If outcome is NOT_ABLE_TO_PROCEED_WITH_REASON: explain the reason_for_vendor politely and say what they can do.
- If outcome is APPROVED: congratulate them, confirm they are an approved vendor and say what happens next using "next".
- Body at most 170 words. Subject at most 10 words and must include the case_ref.
Return ONLY a JSON object: {"subject": "...", "body": "..."}"""

SYSTEM_SUMMARY = """You write a short internal summary for a procurement reviewer.
Use ONLY the facts provided. 3 to 4 plain sentences: the outcome, the most important reasons first,
and the recommended next step. No greetings, no invented facts.
Return ONLY a JSON object: {"summary": "..."}"""


def provider() -> str | None:
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "anthropic"
    if os.environ.get("GEMINI_API_KEY"):
        return "gemini"
    if os.environ.get("OPENAI_API_KEY"):
        return "openai"
    return None


# --------------------------------------------------------------------------
# Fallback text (shown ONLY when the AI is unavailable or fails the checks twice)
# --------------------------------------------------------------------------
def template_vendor_email(ctx: dict) -> dict:
    name, case, status = ctx["vendor_name"], ctx["case_ref"], ctx["status"]
    hello = f"Hello {ctx['contact_name']}," if ctx.get("contact_name") else "Hello,"
    asks = ctx.get("asks") or []
    items = "\n".join(f"  {i}. {a}" for i, a in enumerate(asks, 1))
    if status == "APPROVED":
        return {"subject": f"Vendor onboarding approved - {case}",
                "body": f"{hello}\n\n{name} is now an approved vendor (reference {case}).\n\nRegards,\n{COMPANY}"}
    if status == "PENDING" and asks:
        return {"subject": f"Action needed - {case}",
                "body": f"{hello}\n\nTo finish onboarding {name} we need:\n\n{items}\n\nPlease reply quoting {case}.\n\nRegards,\n{COMPANY}"}
    if status == "PENDING":
        return {"subject": f"Onboarding in progress - {case}",
                "body": f"{hello}\n\nYour submission for {name} ({case}) is in progress. No action is needed from you now.\n\nRegards,\n{COMPANY}"}
    if ctx.get("escalate") or not asks:
        return {"subject": f"Vendor onboarding update - {case}",
                "body": f"{hello}\n\nWe are unable to complete onboarding for {name} (reference {case}) at this time. "
                        f"If you believe this is a mistake, please contact your usual procurement contact.\n\nRegards,\n{COMPANY}"}
    return {"subject": f"Vendor onboarding update - {case}",
            "body": f"{hello}\n\nWe are unable to complete onboarding for {name} ({case}):\n\n{items}\n\nRegards,\n{COMPANY}"}


def template_internal_summary(ctx: dict) -> str:
    lines = [f"{ctx['vendor_name']} ({ctx['country'] or 'country unknown'}) -> {ctx['status']}, risk {ctx['risk_level']} ({ctx['risk_score']}/100)."]
    lines += [f"- {r}" for r in ctx["reasons"][:6]]
    lines.append(f"Next step: {ctx['next_action']}")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Provider call (standard library only, no SDK needed)
# --------------------------------------------------------------------------
def _post(url: str, headers: dict, payload: dict, timeout: int = 30) -> dict:
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def _call(prov: str, prompt: str, system: str = SYSTEM_EMAIL, temperature: float = 0.4) -> str:
    model = os.environ.get("LLM_MODEL") or DEFAULT_MODELS[prov]
    if prov == "anthropic":
        out = _post("https://api.anthropic.com/v1/messages",
                    {"x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01"},
                    {"model": model, "max_tokens": 900, "system": system, "messages": [{"role": "user", "content": prompt}]})
        return "".join(b.get("text", "") for b in out["content"])
    if prov == "gemini":
        out = _post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={os.environ['GEMINI_API_KEY']}",
                    {}, {"systemInstruction": {"parts": [{"text": system}]},
                         "contents": [{"parts": [{"text": prompt}]}],
                         "generationConfig": {"responseMimeType": "application/json", "temperature": temperature}})
        return out["candidates"][0]["content"]["parts"][0]["text"]
    out = _post("https://api.openai.com/v1/chat/completions",
                {"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"},
                {"model": model, "response_format": {"type": "json_object"}, "temperature": temperature,
                 "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]})
    return out["choices"][0]["message"]["content"]


def _parse_json(text: str) -> dict:
    t = text.strip().replace("```json", "").replace("```", "").strip()
    return json.loads(t[t.index("{"): t.rindex("}") + 1])


# --------------------------------------------------------------------------
# Facts handed to the AI (minimal by design)
# --------------------------------------------------------------------------
def vendor_facts(ctx: dict) -> dict:
    f = {"vendor_name": ctx["vendor_name"], "contact_name": ctx.get("contact_name") or "", "case_ref": ctx["case_ref"]}
    asks, st = list(ctx.get("asks") or []), ctx["status"]
    if ctx.get("escalate"):
        f["outcome"] = "NOT_ABLE_TO_PROCEED"          # no reasons, no details: nothing to leak
        return f
    if st == "APPROVED":
        f["outcome"] = "APPROVED"
        f["next"] = "You are now an approved vendor and can be issued purchase orders."
    elif st == "PENDING" and asks:
        f["outcome"] = "MORE_INFORMATION_NEEDED"
        f["items_needed"] = asks
        f["after_reply"] = "We will continue the onboarding as soon as we receive these."
    elif st == "PENDING":
        f["outcome"] = "IN_FINAL_CHECKS"
        f["note"] = "No action is needed from the vendor right now."
    elif asks:
        f["outcome"] = "NOT_ABLE_TO_PROCEED_WITH_REASON"
        f["reason_for_vendor"] = asks
    else:
        f["outcome"] = "NOT_ABLE_TO_PROCEED"
    if ctx.get("resolved") and not ctx.get("escalate"):
        f["resolved_since_last_time"] = list(ctx["resolved"])
    return f


_GENERIC = {"please", "provide", "upload", "send", "confirm", "check", "attach", "resend", "again", "with", "that", "this",
            "your", "about", "which", "their", "have", "does", "from", "into", "they", "them", "also", "the", "and", "for",
            "you", "are", "not", "but", "can", "was", "has", "our", "any", "all", "its", "it's", "gave", "give", "tell"}


def _covers_asks(body_lower: str, asks: list[str], need: float = 0.75) -> bool:
    """True if enough requested items are recognisably mentioned. Each item is reduced to its
    distinctive words (EIN, W-9, GSTIN, routing...), ignoring filler like 'please' or 'provide',
    and counts as covered if any of them appears as a whole word in the email."""
    hit = 0
    for a in asks:
        words = {w.strip(".,()'\"?:;").lower() for w in a.split()}
        words = sorted((w for w in words if len(w) >= 3 and w not in _GENERIC), key=len, reverse=True)[:4]
        if not words or any(re.search(r"(?<![\w-])" + re.escape(w) + r"(?![\w-])", body_lower) for w in words):
            hit += 1
    return hit >= need * len(asks)


def check_vendor_email(subject: str, body: str, ctx: dict, facts: dict) -> list[str]:
    """Deterministic guardrails. Returns a list of problems (empty = safe to show)."""
    problems, low = [], body.lower()
    if not subject.strip() or not body.strip():
        return ["subject or body is empty"]
    if ctx["case_ref"] not in body:
        problems.append(f"the case reference {ctx['case_ref']} must appear in the body")
    bad = [w for w in FORBIDDEN_ALWAYS if w in low]
    if bad:
        problems.append("forbidden wording: " + ", ".join(bad))
    if facts.get("outcome") == "NOT_ABLE_TO_PROCEED":
        bad = [w for w in FORBIDDEN_ESCALATED if w in low]
        if bad:
            problems.append("must give no reason or detail; remove: " + ", ".join(bad))
        if re.search(r"\d{5,}", body.replace(ctx["case_ref"], "")):
            problems.append("must not contain long numbers")
    blob = json.dumps(facts)
    for m in re.findall(r"https?://\S+|www\.\S+|[\w.+-]+@[\w-]+\.[\w.]+", body):
        if m.rstrip(".,)") not in blob:
            problems.append(f"invented contact detail or link: {m}")
            break
    if re.search(r"\[[^\]]+\]|\{\{|<[a-z ]+>", body):
        problems.append("contains a placeholder such as [Name]; write the real text")
    if len(body.split()) > MAX_WORDS:
        problems.append(f"too long ({len(body.split())} words; keep under 170)")
    if COMPANY.lower() not in low:
        problems.append("must be signed 'Procurement Team'")
    if facts.get("outcome") == "MORE_INFORMATION_NEEDED" and not _covers_asks(low, facts["items_needed"]):
        problems.append("did not cover every item in items_needed")
    return problems


def _vendor_prompt(facts: dict) -> str:
    return "Facts (JSON):\n" + json.dumps(facts, ensure_ascii=False) + "\n\nWrite the email now."


def _repair_prompt(prompt: str, draft: dict, problems: list[str]) -> str:
    return (prompt + "\n\nYour previous draft was rejected by an automatic checker.\nPrevious draft:\n"
            + json.dumps(draft, ensure_ascii=False) + "\nProblems to fix:\n- " + "\n- ".join(problems)
            + "\nRewrite it fixing every problem and following ALL the rules. Return ONLY the JSON.")


def draft_vendor_email(prov: str, ctx: dict) -> dict:
    """Returns {email|None, attempts, problems[], error|None}. Two attempts at most."""
    facts = vendor_facts(ctx)
    prompt = _vendor_prompt(facts)
    problems: list[str] = []
    draft: dict = {}
    for attempt in (1, 2):
        p = prompt if attempt == 1 else _repair_prompt(prompt, draft, problems)
        try:
            raw = _call(prov, p, SYSTEM_EMAIL)
        except Exception as e:  # network / auth / quota: no point retrying
            return {"email": None, "attempts": attempt, "problems": problems, "error": f"{type(e).__name__}: {e}"[:200]}
        try:
            data = _parse_json(raw)
            draft = {"subject": str(data["subject"]).strip(), "body": str(data["body"]).strip()}
            problems = check_vendor_email(draft["subject"], draft["body"], ctx, facts)
        except Exception:  # noqa: BLE001  (bad JSON or missing keys)
            draft, problems = {}, ["the reply was not valid JSON with 'subject' and 'body'"]
        if not problems:
            return {"email": draft, "attempts": attempt, "problems": [], "error": None}
    return {"email": None, "attempts": 2, "problems": problems, "error": None}


def draft_summary(prov: str, ctx: dict) -> str | None:
    facts = {"vendor": ctx["vendor_name"], "country": ctx["country"], "outcome": ctx["status"],
             "risk": f"{ctx['risk_level']} ({ctx['risk_score']}/100)", "reasons": ctx["reasons"][:8],
             "resolved_since_last_time": ctx.get("resolved") or [], "recommended_next_step": ctx["next_action"]}
    try:
        s = str(_parse_json(_call(prov, "Facts (JSON):\n" + json.dumps(facts, ensure_ascii=False), SYSTEM_SUMMARY, 0.2))["summary"]).strip()
        return s or None
    except Exception:  # noqa: BLE001
        return None


def build_comms(ctx: dict, use_llm: bool = True) -> dict:
    """ctx: vendor_name, contact_name, case_ref, status, escalate, asks[], reasons[], resolved[],
    risk_score, risk_level, country, next_action."""
    fb_email, fb_summary = template_vendor_email(ctx), template_internal_summary(ctx)
    prov = provider() if use_llm else None
    if not prov:
        return {"vendor_email": fb_email, "internal_summary": fb_summary, "source": "template",
                "vendor_email_source": "fallback", "summary_source": "fallback", "attempts": 0,
                "note": "No AI key set, or AI switched off. This is plain fallback text, not AI-written."}
    res = draft_vendor_email(prov, ctx)
    summ = draft_summary(prov, ctx)
    out = {"vendor_email": res["email"] or fb_email, "internal_summary": summ or fb_summary,
           "vendor_email_source": "llm" if res["email"] else "fallback", "summary_source": "llm" if summ else "fallback",
           "attempts": res["attempts"]}
    out["source"] = f"llm:{prov}" if res["email"] else "template"
    notes = []
    if res["email"] and res["attempts"] == 2:
        notes.append("First draft failed the safety checks, so the AI rewrote it once and the second draft passed.")
    if not res["email"]:
        why = res["error"] or ("the AI draft failed the safety checks twice: " + "; ".join(res["problems"]))
        notes.append(f"AI message not used ({why}). Fallback text shown.")
    if not summ:
        notes.append("Reviewer summary fell back to plain text.")
    out["note"] = " ".join(notes)
    return out
