"""Test submissions (happy paths + edge cases) and the seed vendor master.

All names, IDs and bank numbers are fictional. Identifiers are structurally
valid (real checksums) so the deterministic validators pass where they should.
`documents[].extracted` simulates the output of a document-extraction step
(OCR / vision model) so cross-checking can be demonstrated without real PDFs.
"""
from __future__ import annotations

import validators as V


def D(t, detected=None, **extracted):
    d = {"type": t, "filename": f"{t}.pdf", "extracted": extracted}
    if detected:
        d["detected_type"] = detected
    return d


def in_docs(legal, gstin, pan, holder, acct, skip=()):
    docs = [
        D("certificate_of_incorporation", legal_name=legal),
        D("gst_certificate", legal_name=legal, tax_id=gstin),
        D("pan_card", legal_name=legal, pan=pan),
        D("cancelled_cheque", account_holder=holder, account_number=acct),
    ]
    return [d for d in docs if d["type"] not in skip]


def address(street, city, pc, country, state=None):
    a = {"street": street, "city": city, "postal_code": pc, "country": country}
    if state:
        a["state"] = state
    return a


# ---- identifiers used below -------------------------------------------------
PAN_VERIDIAN = "AABCV4521K"
PAN_SHARMA = "AAAFS9876M"
PAN_HIMALAYA = "AAAFH4455D"
PAN_KAVERI = "AABCK3321M"
PAN_KESTREL = "AABCK7788R"
PAN_GLOBEX = "AABCG7788L"
PAN_GLOBEX_FAKE = "AABCG9911Q"
PAN_ORBIT = "AABCO1122T"

GSTIN_VERIDIAN = V.make_gstin("29", PAN_VERIDIAN)
GSTIN_SHARMA = V.make_gstin("06", PAN_SHARMA)
GSTIN_HIMALAYA = V.make_gstin("02", PAN_HIMALAYA)
GSTIN_KESTREL = V.make_gstin("07", PAN_KESTREL)
GSTIN_GLOBEX = V.make_gstin("27", PAN_GLOBEX)
GSTIN_GLOBEX_FAKE = V.make_gstin("27", PAN_GLOBEX_FAKE)
GSTIN_ORBIT = V.make_gstin("33", PAN_ORBIT)
GSTIN_KESTREL_TYPO = GSTIN_KESTREL[:-1] + ("A" if GSTIN_KESTREL[-1] != "A" else "B")

IBAN_UK_NIMBUS = V.make_iban("GB", "NWBK60161331926819")
IBAN_DE = V.make_iban("DE", "370400440532013000")

SEED_VENDORS = [
    {"vendor_code": "V1001", "legal_name": "Globex Supplies Pvt Ltd", "country": "IN", "tax_id": GSTIN_GLOBEX,
     "bank_key": "IN|HDFC0001234|50100234567890", "case_ref": "VND-SEED-0001"},
    {"vendor_code": "V1002", "legal_name": "Initech Solutions LLC", "country": "US", "tax_id": "84-1234567",
     "bank_key": "US|021000021|000123456789", "case_ref": "VND-SEED-0002"},
    {"vendor_code": "V1003", "legal_name": "Northwind Traders Ltd", "country": "GB", "tax_id": "GB123456789",
     "bank_key": "IBAN|GB82WEST12345698765432", "case_ref": "VND-SEED-0003"},
]

SAMPLES = [
    {
        "id": "happy_in", "kind": "Happy path", "expected": "APPROVED",
        "title": "Veridian Components (India), clean submission",
        "note": "Everything valid and consistent. Shows the full pipeline passing and the vendor being created.",
        "data": {
            "legal_name": "Veridian Components Pvt Ltd", "country": "IN", "entity_type": "company",
            "tax_id": GSTIN_VERIDIAN, "pan": PAN_VERIDIAN, "currency": "INR",
            "contact_name": "Anita Rao", "contact_email": "accounts@veridiancomponents.in",
            "address": address("14 Industrial Layout, Peenya", "Bengaluru", "560058", "IN", "Karnataka"),
            "bank": {"bank_name": "ICICI Bank", "account_holder": "Veridian Components Private Limited",
                     "ifsc": "ICIC0001234", "account_number": "123456789012"},
            "documents": in_docs("Veridian Components Private Limited", GSTIN_VERIDIAN, PAN_VERIDIAN,
                                 "Veridian Components Private Limited", "123456789012"),
        },
    },
    {
        "id": "happy_us", "kind": "Happy path", "expected": "APPROVED",
        "title": "Lakeshore Analytics (US), clean submission",
        "note": "A second country with different rules: EIN format and routing-number checksum.",
        "data": {
            "legal_name": "Lakeshore Analytics LLC", "country": "US", "entity_type": "llc",
            "tax_id": "84-2918374", "currency": "USD",
            "contact_name": "Mark Delaney", "contact_email": "ap@lakeshoreanalytics.com",
            "address": address("200 W Madison St", "Chicago", "60606", "US", "IL"),
            "bank": {"bank_name": "JPMorgan Chase", "account_holder": "Lakeshore Analytics LLC",
                     "routing_number": "021000021", "account_number": "000987654321"},
            "documents": [D("w9", legal_name="Lakeshore Analytics LLC", tax_id="84-2918374"),
                          D("bank_letter", account_holder="Lakeshore Analytics LLC", account_number="000987654321")],
        },
    },
    {
        "id": "edge_trade_name", "kind": "Edge case 1", "expected": "PENDING",
        "title": "Bank account in a trading name (legit but unproven)",
        "note": "Holder 'Sharma Traders' differs from legal 'Sharma Enterprises LLP' but is a declared trading name. "
                "The system asks for proof instead of rejecting a possibly honest vendor.",
        "data": {
            "legal_name": "Sharma Enterprises LLP", "trading_name": "Sharma Traders", "country": "IN", "entity_type": "llp",
            "tax_id": GSTIN_SHARMA, "pan": PAN_SHARMA, "currency": "INR",
            "contact_name": "Vikram Sharma", "contact_email": "vikram@sharmaenterprises.co.in",
            "address": address("Plot 22, Sector 3", "Sonipat", "131001", "IN", "Haryana"),
            "bank": {"bank_name": "State Bank of India", "account_holder": "Sharma Traders",
                     "ifsc": "SBIN0001234", "account_number": "30112233445"},
            "documents": in_docs("Sharma Enterprises LLP", GSTIN_SHARMA, PAN_SHARMA, "Sharma Traders", "30112233445"),
        },
    },
    {
        "id": "edge_name_mismatch", "kind": "Edge case 1b", "expected": "REJECTED",
        "title": "Bank account in an unrelated name (suspicious)",
        "note": "Same type of mismatch, but no trading name or owner explains it. Escalated to compliance; the vendor "
                "email stays neutral and does not reveal why.",
        "data": {
            "legal_name": "Himalaya Agro Foods LLP", "country": "IN", "entity_type": "llp",
            "tax_id": GSTIN_HIMALAYA, "pan": PAN_HIMALAYA, "currency": "INR",
            "contact_name": "Neha Verma", "contact_email": "neha@himalayaagro.in",
            "address": address("Mall Road", "Shimla", "171001", "IN", "Himachal Pradesh"),
            "bank": {"bank_name": "Axis Bank", "account_holder": "Rajesh Kumar Enterprises",
                     "ifsc": "UTIB0002345", "account_number": "917020012345678"},
            "documents": in_docs("Himalaya Agro Foods LLP", GSTIN_HIMALAYA, PAN_HIMALAYA, "Rajesh Kumar Enterprises", "917020012345678"),
        },
    },
    {
        "id": "edge_tax_country", "kind": "Edge case 2", "expected": "PENDING",
        "title": "Valid-looking tax ID, but for the wrong country",
        "note": "Vendor says India but gives a UK VAT number. It is well formed, just not an Indian GSTIN. "
                "The message tells the vendor exactly what is wrong.",
        "data": {
            "legal_name": "Kaveri Logistics Pvt Ltd", "country": "IN", "entity_type": "company",
            "tax_id": "GB555123456", "pan": PAN_KAVERI, "currency": "INR",
            "contact_name": "Suresh Iyer", "contact_email": "suresh@kaverilogistics.in",
            "address": address("12 Harbour Road", "Chennai", "600001", "IN", "Tamil Nadu"),
            "bank": {"bank_name": "State Bank of India", "account_holder": "Kaveri Logistics Pvt Ltd",
                     "ifsc": "SBIN0004567", "account_number": "20019876543"},
            "documents": in_docs("Kaveri Logistics Pvt Ltd", "GB555123456", PAN_KAVERI, "Kaveri Logistics Pvt Ltd", "20019876543"),
        },
    },
    {
        "id": "edge_foreign_bank", "kind": "Edge case 3", "expected": "PENDING",
        "title": "Everything is valid, but the bank is in another country",
        "note": "Each field passes alone (valid UK VAT, valid IBAN). Only cross-checking shows a UK company with a "
                "German bank account and no explanation. Subtle, so the system asks why instead of guessing.",
        "data": {
            "legal_name": "Brightwell Packaging Ltd", "country": "GB", "entity_type": "company",
            "tax_id": "GB987654321", "currency": "GBP",
            "contact_name": "Helen Marsh", "contact_email": "finance@brightwellpackaging.co.uk",
            "address": address("8 Canal Street", "Manchester", "M1 3HE", "GB"),
            "bank": {"bank_name": "Deutsche Bank", "account_holder": "Brightwell Packaging Limited", "iban": IBAN_DE},
            "documents": [D("certificate_of_incorporation", legal_name="Brightwell Packaging Limited"),
                          D("vat_certificate", legal_name="Brightwell Packaging Limited", tax_id="GB987654321"),
                          D("bank_letter", account_holder="Brightwell Packaging Limited", account_number=IBAN_DE)],
        },
    },
    {
        "id": "edge_resubmit_a", "kind": "Edge case 4 (step 1 of 2)", "expected": "PENDING",
        "title": "Resubmission: first attempt has a typo and a missing document",
        "note": "Run this first. The GSTIN has a wrong check digit and the PAN card is missing.",
        "data": {
            "case_ref": "VND-DEMO-0042",
            "legal_name": "Kestrel Tech Solutions Pvt Ltd", "country": "IN", "entity_type": "company",
            "tax_id": GSTIN_KESTREL_TYPO, "pan": PAN_KESTREL, "currency": "INR",
            "contact_name": "Rohan Mehta", "contact_email": "rohan@kestreltech.in",
            "address": address("5 Nehru Place", "New Delhi", "110019", "IN", "Delhi"),
            "bank": {"bank_name": "HDFC Bank", "account_holder": "Kestrel Tech Solutions Private Limited",
                     "ifsc": "HDFC0000456", "account_number": "50200098765432"},
            "documents": in_docs("Kestrel Tech Solutions Private Limited", GSTIN_KESTREL_TYPO, PAN_KESTREL,
                                 "Kestrel Tech Solutions Private Limited", "50200098765432", skip=("pan_card",)),
        },
    },
    {
        "id": "edge_resubmit_b", "kind": "Edge case 4 (step 2 of 2)", "expected": "APPROVED",
        "title": "Resubmission: the vendor fixes both issues",
        "note": "Run after step 1. Same case reference, so the system links the runs and shows what was resolved.",
        "data": {
            "case_ref": "VND-DEMO-0042",
            "legal_name": "Kestrel Tech Solutions Pvt Ltd", "country": "IN", "entity_type": "company",
            "tax_id": GSTIN_KESTREL, "pan": PAN_KESTREL, "currency": "INR",
            "contact_name": "Rohan Mehta", "contact_email": "rohan@kestreltech.in",
            "address": address("5 Nehru Place", "New Delhi", "110019", "IN", "Delhi"),
            "bank": {"bank_name": "HDFC Bank", "account_holder": "Kestrel Tech Solutions Private Limited",
                     "ifsc": "HDFC0000456", "account_number": "50200098765432"},
            "documents": in_docs("Kestrel Tech Solutions Private Limited", GSTIN_KESTREL, PAN_KESTREL,
                                 "Kestrel Tech Solutions Private Limited", "50200098765432"),
        },
    },
    {
        "id": "edge_bank_hijack", "kind": "Edge case 5", "expected": "REJECTED",
        "title": "New 'vendor' reuses an existing vendor's bank account",
        "note": "A look-alike name ('Supplles' with two l's) using the bank account of the approved vendor Globex Supplies. "
                "Caught by comparing against the vendor master, not by anything on the form itself.",
        "data": {
            "legal_name": "Globex Supplles Pvt Ltd", "country": "IN", "entity_type": "company",
            "tax_id": GSTIN_GLOBEX_FAKE, "pan": PAN_GLOBEX_FAKE, "currency": "INR",
            "contact_name": "A. Kumar", "contact_email": "billing@globex-supplies-pay.com",
            "address": address("Unit 9, Andheri East", "Mumbai", "400069", "IN", "Maharashtra"),
            "bank": {"bank_name": "HDFC Bank", "account_holder": "Globex Supplles Pvt Ltd",
                     "ifsc": "HDFC0001234", "account_number": "50100234567890"},
            "documents": in_docs("Globex Supplles Pvt Ltd", GSTIN_GLOBEX_FAKE, PAN_GLOBEX_FAKE, "Globex Supplles Pvt Ltd", "50100234567890"),
        },
    },
    {
        "id": "edge_wrong_doc", "kind": "Edge case 6", "expected": "PENDING",
        "title": "Wrong document attached",
        "note": "The file labelled 'VAT certificate' is classified as a bank statement. The vendor is told which file is wrong.",
        "data": {
            "legal_name": "Nimbus Cloud Services Ltd", "country": "GB", "entity_type": "company",
            "tax_id": "GB246813579", "currency": "GBP",
            "contact_name": "Priya Nair", "contact_email": "ap@nimbuscloud.co.uk",
            "address": address("1 Fleet Place", "London", "EC4M 7RA", "GB"),
            "bank": {"bank_name": "NatWest", "account_holder": "Nimbus Cloud Services Limited", "iban": IBAN_UK_NIMBUS},
            "documents": [D("certificate_of_incorporation", legal_name="Nimbus Cloud Services Limited"),
                          D("vat_certificate", detected="bank_statement", account_holder="Nimbus Cloud Services Limited"),
                          D("bank_letter", account_holder="Nimbus Cloud Services Limited", account_number=IBAN_UK_NIMBUS)],
        },
    },
    {
        "id": "edge_near_name", "kind": "Edge case 7", "expected": "PENDING",
        "title": "Bank holder name is close but not identical",
        "note": "'Orbit Tech Solutions' vs 'Orbit Technology Solutions Pvt Ltd' sits in the grey zone (80-90% similar). "
                "Not clean enough to approve, not different enough to reject.",
        "data": {
            "legal_name": "Orbit Technology Solutions Pvt Ltd", "country": "IN", "entity_type": "company",
            "tax_id": GSTIN_ORBIT, "pan": PAN_ORBIT, "currency": "INR",
            "contact_name": "Lakshmi Narayan", "contact_email": "lakshmi@orbittech.in",
            "address": address("30 Anna Salai", "Chennai", "600002", "IN", "Tamil Nadu"),
            "bank": {"bank_name": "ICICI Bank", "account_holder": "Orbit Tech Solutions",
                     "ifsc": "ICIC0006789", "account_number": "600701234567"},
            "documents": in_docs("Orbit Technology Solutions Pvt Ltd", GSTIN_ORBIT, PAN_ORBIT, "Orbit Tech Solutions", "600701234567"),
        },
    },
    {
        "id": "edge_incomplete", "kind": "Edge case 8", "expected": "PENDING",
        "title": "Incomplete form",
        "note": "Missing EIN, routing number and W-9. One message lists everything needed at once.",
        "data": {
            "legal_name": "Zen Garden Foods Inc", "country": "US", "entity_type": "company", "currency": "USD",
            "contact_email": "owner@zengardenfoods.com",
            "address": address("77 Pine Ave", "Portland", "97201", "US", "OR"),
            "bank": {"bank_name": "Wells Fargo", "account_holder": "Zen Garden Foods Inc", "account_number": "4455667788"},
            "documents": [D("bank_letter", account_holder="Zen Garden Foods Inc", account_number="4455667788")],
        },
    },
    {
        "id": "edge_sanctions", "kind": "Edge case 9", "expected": "REJECTED",
        "title": "Restricted country (demo sanctions list)",
        "note": "Unsupported country AND on the demo restricted list. Compliance block takes priority.",
        "data": {
            "legal_name": "Persepolis Trading Co", "country": "IR", "entity_type": "company", "tax_id": "IR-4411223344",
            "currency": "EUR", "contact_email": "info@persepolis-trading.example",
            "address": address("Valiasr St", "Tehran", "1914", "IR"),
            "bank": {"bank_name": "Example Bank", "account_holder": "Persepolis Trading Co", "iban": "IR000000000000000000000000"},
            "documents": [],
        },
    },
]

BY_ID = {s["id"]: s for s in SAMPLES}
