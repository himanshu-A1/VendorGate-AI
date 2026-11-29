"""Run with:  python tests/test_llm.py   (or: pytest -q)

Tests the AI drafting path WITHOUT internet by swapping in a fake model.
Checks: good draft accepted, bad draft repaired once, double failure falls back,
provider errors fall back, and the AI is never told why a suspicious case was flagged.
"""
import json
import os
import sys
import tempfile
import urllib.error
from contextlib import contextmanager

os.environ["VENDORGATE_DB"] = os.path.join(tempfile.mkdtemp(), "llm_test.db")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import db  # noqa: E402
import engine  # noqa: E402
import llm  # noqa: E402
import samples  # noqa: E402


@contextmanager
def fake_model(fn):
    keys = ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY")
    saved = {k: os.environ.pop(k, None) for k in keys}
    os.environ["GEMINI_API_KEY"] = "fake-test-key"
    real = llm._call
    llm._call = fn
    try:
        yield
    finally:
        llm._call = real
        for k in keys:
            os.environ.pop(k, None)
            if saved[k] is not None:
                os.environ[k] = saved[k]


def facts_in(prompt):
    return json.loads(prompt.split("Facts (JSON):\n")[1].split("\n\nWrite the email now.")[0])


def good_model(prov, prompt, system=None, temperature=0.4):
    if system == llm.SYSTEM_SUMMARY:
        return json.dumps({"summary": "AI summary: needs vendor action."})
    f = facts_in(prompt)
    items = "\n".join(f"{i}. {a}" for i, a in enumerate(f.get("items_needed", []), 1))
    body = f"Hello,\n\nRegarding {f['case_ref']}.\n{items}\n\nRegards,\nProcurement Team"
    return json.dumps({"subject": f"About {f['case_ref']}", "body": body})


def run(sample_id, use_llm=True):
    db.reset(samples.SEED_VENDORS)
    return [e for e in engine.run_pipeline(samples.BY_ID[sample_id]["data"], use_llm=use_llm) if e["type"] == "final"][0]["comms"]


def test_ai_draft_is_used_when_it_passes_checks():
    with fake_model(good_model):
        c = run("edge_trade_name")
    assert c["vendor_email_source"] == "llm" and c["attempts"] == 1 and c["source"] == "llm:gemini"
    assert "Sharma Traders" in c["vendor_email"]["body"] and c["summary_source"] == "llm"


def test_bad_draft_is_repaired_once():
    calls = {"n": 0}

    def model(prov, prompt, system=None, temperature=0.4):
        if system == llm.SYSTEM_SUMMARY:
            return good_model(prov, prompt, system)
        calls["n"] += 1
        if calls["n"] == 1:  # first draft breaks the rules
            return json.dumps({"subject": "x", "body": "We suspect fraud. Procurement Team"})
        assert "Problems to fix" in prompt and "forbidden wording" in prompt  # repair prompt carries the exact problems
        return good_model(prov, prompt, system)

    with fake_model(model):
        c = run("edge_trade_name")
    assert c["vendor_email_source"] == "llm" and c["attempts"] == 2 and "rewrote it once" in c["note"]


def test_two_bad_drafts_fall_back_and_say_so():
    def model(prov, prompt, system=None, temperature=0.4):
        if system == llm.SYSTEM_SUMMARY:
            return good_model(prov, prompt, system)
        return json.dumps({"subject": "x", "body": "no case ref here, regards Procurement Team"})

    with fake_model(model):
        c = run("edge_trade_name")
    assert c["vendor_email_source"] == "fallback" and c["source"] == "template" and "failed the safety checks twice" in c["note"]
    assert c["summary_source"] == "llm"  # summary is independent of the email


def test_provider_error_falls_back_without_crashing():
    def model(*a, **k):
        raise urllib.error.HTTPError("u", 429, "Too Many Requests", {}, None)

    with fake_model(model):
        c = run("edge_trade_name")
    assert c["vendor_email_source"] == "fallback" and "HTTPError" in c["note"]


def test_invalid_json_is_retried_then_falls_back():
    def model(prov, prompt, system=None, temperature=0.4):
        return "Sure! Here is your email" if system != llm.SYSTEM_SUMMARY else good_model(prov, prompt, system)

    with fake_model(model):
        c = run("edge_trade_name")
    assert c["vendor_email_source"] == "fallback" and c["attempts"] == 2


def test_ai_is_never_told_why_a_suspicious_case_was_flagged():
    seen = []

    def model(prov, prompt, system=None, temperature=0.4):
        if system != llm.SYSTEM_SUMMARY:
            seen.append(prompt)
        return json.dumps({"subject": "VND update", "body": f"Hello,\n\nWe are unable to complete onboarding at this time. Please contact your usual procurement contact. Ref {facts_in(prompt)['case_ref']}\n\nRegards,\nProcurement Team"}) \
            if system != llm.SYSTEM_SUMMARY else json.dumps({"summary": "Escalated."})

    with fake_model(model):
        c = run("edge_name_mismatch")
    assert c["vendor_email_source"] == "llm"
    prompt = seen[0]
    for secret in ("Rajesh", "NAME_MISMATCH", "third-party", "payment-fraud", "mismatch", "UTIB", "917020012345678"):
        assert secret not in prompt, secret
    assert '"outcome": "NOT_ABLE_TO_PROCEED"' in prompt and "items_needed" not in prompt


def test_escalated_draft_that_explains_why_is_rejected_by_guardrails():
    def model(prov, prompt, system=None, temperature=0.4):
        if system == llm.SYSTEM_SUMMARY:
            return json.dumps({"summary": "ok"})
        cr = facts_in(prompt)["case_ref"]
        return json.dumps({"subject": cr, "body": f"{cr}: after a compliance review of your bank account we cannot proceed. Procurement Team"})

    with fake_model(model):
        c = run("edge_name_mismatch")
    assert c["vendor_email_source"] == "fallback"
    assert "compliance" not in c["vendor_email"]["body"].lower()


def test_guardrails_reject_invented_links_placeholders_and_missing_items():
    ctx = {"case_ref": "VND-2026-0001", "asks": ["Please provide your EIN.", "Please upload your IRS Form W-9."], "escalate": False, "status": "PENDING"}
    facts = llm.vendor_facts(ctx | {"vendor_name": "X", "contact_name": ""})
    ok_body = "Hello,\n1. Please send your EIN.\n2. Upload your Form W-9.\nRef VND-2026-0001\nProcurement Team"
    assert llm.check_vendor_email("s", ok_body, ctx, facts) == []
    assert any("invented" in p for p in llm.check_vendor_email("s", ok_body + "\nVisit https://evil.example", ctx, facts))
    assert any("placeholder" in p for p in llm.check_vendor_email("s", ok_body + " [Your Name]", ctx, facts))
    assert any("did not cover" in p for p in llm.check_vendor_email("s", "Hello VND-2026-0001 Procurement Team, please reply soon.", ctx, facts))


def test_resubmission_thanks_vendor_for_fixed_items():
    seen = []

    def model(prov, prompt, system=None, temperature=0.4):
        if system != llm.SYSTEM_SUMMARY:
            seen.append(prompt)
        return good_model(prov, prompt, system)

    db.reset(samples.SEED_VENDORS)
    with fake_model(model):
        for sid in ("edge_resubmit_a", "edge_resubmit_b"):
            list(engine.run_pipeline(samples.BY_ID[sid]["data"], use_llm=True))
    assert "resolved_since_last_time" in seen[-1] and "pan_card" not in seen[-1].lower() or "PAN card" in seen[-1]


def test_no_key_means_clearly_labelled_fallback():
    saved = {k: os.environ.pop(k, None) for k in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY")}
    try:
        c = run("edge_trade_name")
    finally:
        for k, v in saved.items():
            if v:
                os.environ[k] = v
    assert c["vendor_email_source"] == "fallback" and "not AI-written" in c["note"]


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print("PASS", name)
        except Exception as e:  # noqa: BLE001
            failed += 1
            print("FAIL", name, "->", repr(e))
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
