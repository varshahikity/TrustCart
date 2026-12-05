"""Read a GST registration certificate (form GST REG-06 layout) from OCR rows."""
import re

from services import document_fields as df

GST_LABELS = {
    "gstin": r"(?:gstin|gst\s*identification\s*number|registration\s*(?:number|no)|gst\s*(?:number|no))\.?",
    "legal_name": r"legal\s*name",
    "trade_name": r"trade\s*name(?:\s*,?\s*if\s*any)?",
    "constitution": r"constitution(?:\s*of\s*business)?",
    "principal_address": r"address\s*of\s*principal(?:\s*place)?(?:\s*of\s*business)?|principal\s*place(?:\s*of\s*business)?|registered\s*address",
    "registration_date": r"date\s*of\s*(?:liability|registration)|effective\s*date",
    "validity": r"period\s*of\s*validity|valid\s*(?:from|until|upto)",
    "gst_status": r"(?:gstin\s*)?status",
}
GST_ORDER = ["trade_name", "legal_name", "constitution", "principal_address", "registration_date", "validity",
             "gst_status", "gstin"]
GST_WRAPS = {"principal_address": 3, "legal_name": 1, "trade_name": 1}

CONSTITUTION = [  # (canonical key, pattern)
    ("sole_proprietorship", r"propriet"), ("llp", r"limited\s+liability\s+partnership|\bllp\b"),
    ("partnership", r"partnership"), ("private_limited", r"private\s+limited|pvt"),
    ("public_limited", r"public\s+limited"), ("huf", r"hindu\s+undivided|huf"),
]
BUSINESS_TYPE_KEY = {"Sole proprietorship": "sole_proprietorship", "Partnership": "partnership", "LLP": "llp",
                     "Private limited company": "private_limited"}


def constitution_key(text):
    t = (text or "").lower()
    for key, pat in CONSTITUTION:
        if re.search(pat, t):
            return key
    return "other" if t.strip() else None


def parse_certificate(rows):
    """OCR rows -> {field: {"value", "confidence"}} for a GST certificate."""
    fields = df.parse_fields(rows, labels=GST_LABELS, order=GST_ORDER, wraps=GST_WRAPS)
    if "gstin" in fields:
        m = re.search(r"[0-9]{2}[A-Z0-9]{13}", re.sub(r"[\s\-]", "", fields["gstin"]["value"].upper()))
        fields["gstin"]["value"] = m.group(0) if m else fields["gstin"]["value"].upper()
    return fields
