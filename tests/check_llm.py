"""Checks that your LLM key works. Run from the project folder:

    python tests/check_llm.py

Step 1  finds the key (environment variable or .streamlit/secrets.toml)
Step 2  makes one tiny API call and explains any error in plain words
Step 3  runs four real sample submissions through the pipeline with the AI on
        and prints the vendor email the AI wrote (or says it fell back)
"""
import json
import os
import sys
import tempfile
import urllib.error

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
os.environ.setdefault("VENDORGATE_DB", os.path.join(tempfile.mkdtemp(), "check.db"))

KEYS = ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY", "LLM_MODEL")


def load_secrets_file():
    path = os.path.join(ROOT, ".streamlit", "secrets.toml")
    if not os.path.exists(path):
        return False
    try:
        import tomllib
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except Exception as e:  # noqa: BLE001
        print(f"  Could not read {path}: {e}")
        return False
    for k in KEYS:
        if data.get(k) and not os.environ.get(k):
            os.environ[k] = str(data[k])
    return True


def explain_http_error(e: urllib.error.HTTPError) -> str:
    try:
        body = e.read().decode("utf-8", "replace")[:400]
    except Exception:  # noqa: BLE001
        body = ""
    hints = {
        400: "Usually an invalid or malformed API key, or an unsupported request. Re-copy the key from aistudio.google.com.",
        401: "The key was rejected. Re-copy it, with no spaces or quotes inside.",
        403: "The key is valid but not allowed to use this model or API (or the Generative Language API is disabled for its project).",
        404: "The model name does not exist for your key. Set LLM_MODEL to a model shown in Google AI Studio.",
        429: "Rate limit or free-tier quota reached. Wait a minute and retry.",
    }
    return f"HTTP {e.code}. {hints.get(e.code, 'Unexpected error from the provider.')}\n  Provider said: {body}"


def mask(k: str) -> str:
    return k[:4] + "..." + k[-3:] if len(k) > 10 else "(too short?)"


def main() -> int:
    print("Step 1: find the key")
    found_file = load_secrets_file()
    import llm
    prov = llm.provider()
    if not prov:
        print("  FAIL: no API key found.")
        print("  Put GEMINI_API_KEY = \"your-key\" in vendorgate/.streamlit/secrets.toml (file exists: %s)," % found_file)
        print("  or set the GEMINI_API_KEY environment variable, then run this again.")
        return 1
    keyname = {"anthropic": "ANTHROPIC_API_KEY", "gemini": "GEMINI_API_KEY", "openai": "OPENAI_API_KEY"}[prov]
    model = os.environ.get("LLM_MODEL") or llm.DEFAULT_MODELS[prov]
    print(f"  OK: provider = {prov}, key = {mask(os.environ[keyname])}, model = {model}")
    others = [k for k in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY") if os.environ.get(k) and k != keyname]
    if others:
        print(f"  NOTE: {', '.join(others)} is also set, but {keyname} takes priority. Remove the others to force Gemini.")

    print("\nStep 2: one tiny API call")
    try:
        out = llm._call(prov, 'Reply with exactly this JSON and nothing else: {"ok": true}')
        print(f"  OK: the model answered: {out.strip()[:80]}")
    except urllib.error.HTTPError as e:
        print("  FAIL:", explain_http_error(e))
        return 1
    except Exception as e:  # noqa: BLE001
        print(f"  FAIL: {type(e).__name__}: {e}")
        print("  If this is a network/timeout error, check your internet connection or firewall.")
        return 1

    print("\nStep 3: real pipeline runs with the LLM switched on")
    import db, engine, samples
    db.init_db(samples.SEED_VENDORS)
    cases = [("edge_trade_name", "PENDING: AI writes a request for proof of the trading name"),
             ("edge_foreign_bank", "PENDING: AI asks why the bank is in another country"),
             ("edge_name_mismatch", "REJECTED + escalated: AI writes a neutral decline with NO reason"),
             ("happy_in", "APPROVED: AI writes a welcome email")]
    problems = 0
    for sid, expect in cases:
        final = [e for e in engine.run_pipeline(samples.BY_ID[sid]["data"], use_llm=True, source="check") if e["type"] == "final"][0]
        c = final["comms"]
        status = final["decision"]["status"]
        ok = c.get("vendor_email_source") == "llm"
        problems += not ok
        print(f"\n  [{'PASS' if ok else 'FAIL'}] {sid} -> {status}   ({expect})")
        print(f"        vendor message written by: {'AI' if ok else 'FALLBACK TEXT'}   attempts: {c.get('attempts')}   summary by: {'AI' if c.get('summary_source') == 'llm' else 'fallback'}")
        if c.get("note"):
            print(f"        note: {c['note']}")
        print(f"        subject: {c['vendor_email']['subject']}")
        print("        " + c["vendor_email"]["body"].replace("\n", "\n        "))
    print("\n" + ("All good: the LLM is working end to end." if not problems else
                  f"{problems} case(s) used fallback text instead of AI. Read the 'note' lines above for the reason."))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
