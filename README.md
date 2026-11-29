# VendorGate: vendor onboarding verification (Zamp case study, PS-2)

Takes a vendor submission, runs eight visible stages, and returns **APPROVED / PENDING / REJECTED** with the reasoning.
For anything not approved it drafts the message back to the vendor. Every run lands in a dashboard with an audit trail.

## Run it
```bash
pip install -r requirements.txt
streamlit run app.py
```
Works with no API key (templates write the messages). To use an LLM for message drafting, set `ANTHROPIC_API_KEY`,
`GEMINI_API_KEY` or `OPENAI_API_KEY` (env var or `.streamlit/secrets.toml`). Override the model with `LLM_MODEL`.

Deploy free: push to GitHub, then Streamlit Community Cloud > New app > `app.py`. Add the key under Secrets.
The SQLite file resets on redeploy, so use *Dashboard > Reset and run all samples* before a demo.

Tests: `python tests/test_engine.py` (logic), `python tests/test_llm.py` (AI drafting with a fake model), `python tests/smoke_ui.py` (every page), and `python tests/check_llm.py` (checks YOUR key against the real API).

## The idea in one paragraph
Code decides everything that has an exact answer (formats, checksums, name similarity, duplicates, the status).
The AI writes the words: the vendor message is written from scratch every time (no fixed template) and so is the
reviewer summary. Code then checks every AI draft (case reference present, no forbidden wording, no invented links,
every requested item covered, sensible length). A draft that fails is sent back to the AI once with the exact
problems. For suspicious cases the AI is told nothing about why (only "unable to proceed"), so it cannot leak it.
Plain fallback text appears only if the AI is unavailable or fails twice, and the UI labels it as fallback.

## Pipeline
1. **Intake**: assign case reference, link resubmissions
2. **Completeness**: required fields and documents per country
3. **Format**: GSTIN checksum, PAN, IFSC, IBAN mod-97, US routing checksum, EIN, VAT
4. **Cross-field consistency**: country vs tax ID vs bank vs currency vs entity type, PAN inside GSTIN
5. **Identity and documents**: bank holder vs legal name (trading name, sole proprietor), document vs form
6. **Risk**: duplicates, bank-account reuse, look-alike names, look-alike characters, demo sanctions list
7. **Decision**: severity ladder, risk score
8. **Communication**: vendor message and reviewer summary

Severity ladder: pass, warn (3+ forces review), review, **fix** (PENDING + message), **reject**, **crit** (REJECTED + escalate).

## Demo order (about 5 minutes)
Press **Reset demo data** first, then:
1. **Veridian (India), clean** -> APPROVED. Point at the live stages and the vendor being created.
2. **Trading name** -> PENDING. "Same mismatch as the next one, different treatment."
3. **Unrelated bank holder** -> REJECTED and escalated. Open the message: it is neutral on purpose.
4. **Foreign bank, everything else valid** -> PENDING. The subtle one: each field passes alone.
5. **Resubmission step 1, then step 2** -> PENDING then APPROVED, with the "what changed" panel.
6. **Bank-account reuse** -> REJECTED. Caught against the vendor master, not the form.
7. Dashboard, then Run details > Human review (an override is audited).

Also available: wrong country tax ID, wrong document attached, near-match name, incomplete form, restricted country.

## Edge cases and why they are not trivial
| Edge case | What it shows |
|---|---|
| Trading name vs unrelated name | Same signal, different judgment: ask for proof vs escalate |
| Valid format, wrong country | Detects which country the ID belongs to and says so |
| Valid fields, foreign bank | Only cross-checking reveals it; asks "why" instead of guessing |
| Resubmission | Remembers context, re-checks from scratch, shows resolved / still open / new |
| Bank-account reuse + look-alike name | Needs the vendor master, not just the form |
| Near-match name (80-90%) | Grey zone: neither approve nor reject |

## Questions to be ready for
- **Why not let the LLM decide?** Exact rules should be repeatable and auditable. The LLM is for language.
- **How do you stop the AI saying something wrong to a vendor?** It only sees minimal facts; code checks each draft; one repair attempt; labelled fallback. For escalated cases it is never told the reason.
- **Why PENDING vs REJECTED?** Fixable by the vendor = pending. Suspicious = reject and escalate. Duplicate = reject.
- **How are thresholds chosen?** `MATCH=90`, `NEAR=80` in `engine.py`. Tuned on the samples, would be tuned on real data.
- **What if the LLM is down?** Falls back to plain text, clearly labelled. Tested path.
- **What would you build next?** Real OCR/document upload, GST portal and Companies House lookups, email in/out, ERP write-back, more countries.

## Assumptions (state these in the interview)
Structured submissions (form or JSON); document contents arrive as extracted fields (simulating OCR); vendors are linked by
case reference; vendor master = approved vendors plus 3 seeded; sanctions list is a small fictional demo; 12 minutes of manual
review per vendor for the time-saved metric; nothing is ever sent automatically.

## Files
`app.py` UI | `engine.py` pipeline and decision | `validators.py` checksums and matching | `llm.py` messages |
`db.py` SQLite | `samples.py` test data | `tests/` tests
