"""Run with:  python tests/test_engine.py   (or: pytest -q)

Every sample must land on its expected status, and the important edge-case
behaviours are asserted explicitly. Uses a throwaway database.
"""
import os
import sys
import tempfile

os.environ["VENDORGATE_DB"] = os.path.join(tempfile.mkdtemp(), "test.db")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import db  # noqa: E402
import engine  # noqa: E402
import samples  # noqa: E402
import validators as V  # noqa: E402


def run(sample_id):
    final = [e for e in engine.run_pipeline(samples.BY_ID[sample_id]["data"], use_llm=False, source="test") if e["type"] == "final"][0]
    codes = {f["code"] for s in final["stages"] for f in s["findings"]}
    return final, codes


def fresh():
    db.reset(samples.SEED_VENDORS)


def test_validators():
    assert V.check_tax_id("IN", "27AAPFU0939F1ZV")["ok"]            # known-valid GSTIN
    assert not V.check_tax_id("IN", samples.GSTIN_KESTREL_TYPO)["ok"]  # wrong check digit
    assert V.check_iban("DE89 3704 0044 0532 0130 00")["ok"]
    assert not V.check_iban("DE89 3704 0044 0532 0130 01")["ok"]
    assert V.check_us_routing("021000021")["ok"] and not V.check_us_routing("021000022")["ok"]
    assert V.detect_tax_countries("GB555123456") == ["GB"]
    assert V.name_similarity("Veridian Components Private Limited", "Veridian Components Pvt Ltd") == 100
    assert V.name_similarity("Sharma", "Sharma Enterprises") < 60       # no subset matching
    assert V.has_mixed_script("Globex Suppliеs")                        # Cyrillic 'е'


def test_all_samples_match_expected():
    fresh()
    for s in samples.SAMPLES:
        final, _ = run(s["id"])
        assert final["decision"]["status"] == s["expected"], (s["id"], final["decision"]["status"])


def test_trading_name_is_pending_not_rejected():
    fresh()
    final, codes = run("edge_trade_name")
    assert final["decision"]["status"] == "PENDING" and "TRADE_NAME_UNPROVEN" in codes
    assert not final["decision"]["escalate"]


def test_unrelated_holder_is_escalated_and_vendor_email_is_neutral():
    fresh()
    final, codes = run("edge_name_mismatch")
    assert "NAME_MISMATCH" in codes and final["decision"]["escalate"]
    body = final["comms"]["vendor_email"]["body"].lower()
    assert "fraud" not in body and "rajesh" not in body  # never leak why


def test_wrong_country_tax_id():
    fresh()
    _, codes = run("edge_tax_country")
    assert "TAX_COUNTRY_MISMATCH" in codes


def test_foreign_bank_needs_explanation():
    fresh()
    _, codes = run("edge_foreign_bank")
    assert "FOREIGN_BANK" in codes
    data = dict(samples.BY_ID["edge_foreign_bank"]["data"])
    data["bank"] = {**data["bank"], "country_reason": "Group treasury account in Frankfurt"}
    final = [e for e in engine.run_pipeline(data, use_llm=False) if e["type"] == "final"][0]
    assert {f["code"] for s in final["stages"] for f in s["findings"]} >= {"FOREIGN_BANK_EXPLAINED"}


def test_resubmission_links_and_diffs():
    fresh()
    a, _ = run("edge_resubmit_a")
    b, _ = run("edge_resubmit_b")
    assert a["decision"]["status"] == "PENDING" and b["decision"]["status"] == "APPROVED"
    assert {x["code"] for x in b["diff"]["resolved"]} == {"TAX_FORMAT", "MISSING_DOC:pan_card"}
    assert not b["diff"]["still_open"] and not b["diff"]["new"]


def test_bank_hijack_detected_against_vendor_master():
    fresh()
    final, codes = run("edge_bank_hijack")
    assert "BANK_COLLISION" in codes and "LOOKALIKE_NAME" in codes and final["decision"]["escalate"]


def test_duplicate_onboarding_after_approval():
    fresh()
    run("happy_in")
    final, codes = run("happy_in")
    assert "DUPLICATE_VENDOR" in codes and final["decision"]["status"] == "REJECTED"


def test_malformed_input_does_not_crash():
    fresh()
    for bad in ({}, {"country": "IN"}, {"legal_name": None, "bank": "oops", "documents": "x"}, {"country": "XX", "bank": {}}):
        final = [e for e in engine.run_pipeline(bad, use_llm=False) if e["type"] == "final"][0]
        assert final["decision"]["status"] in ("PENDING", "REJECTED")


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
