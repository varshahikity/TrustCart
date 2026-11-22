"""GSTIN structure and consistency checks (Phase 1). Pure functions, no network.

A GSTIN has 15 characters: state code (2), PAN (10), entity number (1), 'Z' (1), checksum (1).
A structurally valid GSTIN does not prove the registration is active or that the person
submitting it owns it. Those need an official record and ownership matching (gst_ownership.py).
"""
import re

CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
GSTIN_RE = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
PAN_RE = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")

STATES = {
    "01": "Jammu and Kashmir", "02": "Himachal Pradesh", "03": "Punjab", "04": "Chandigarh", "05": "Uttarakhand",
    "06": "Haryana", "07": "Delhi", "08": "Rajasthan", "09": "Uttar Pradesh", "10": "Bihar", "11": "Sikkim",
    "12": "Arunachal Pradesh", "13": "Nagaland", "14": "Manipur", "15": "Mizoram", "16": "Tripura",
    "17": "Meghalaya", "18": "Assam", "19": "West Bengal", "20": "Jharkhand", "21": "Odisha", "22": "Chhattisgarh",
    "23": "Madhya Pradesh", "24": "Gujarat", "25": "Daman and Diu", "26": "Dadra and Nagar Haveli and Daman and Diu",
    "27": "Maharashtra", "29": "Karnataka", "30": "Goa", "31": "Lakshadweep", "32": "Kerala", "33": "Tamil Nadu",
    "34": "Puducherry", "35": "Andaman and Nicobar Islands", "36": "Telangana", "37": "Andhra Pradesh",
    "38": "Ladakh", "97": "Other Territory", "99": "Centre Jurisdiction",
}
# 4th character of a PAN says what kind of taxpayer it is
PAN_ENTITY = {"P": "Individual", "C": "Company", "H": "Hindu Undivided Family", "F": "Firm or LLP",
              "A": "Association of Persons", "T": "Trust", "B": "Body of Individuals", "L": "Local authority",
              "J": "Artificial juridical person", "G": "Government"}
# business type chosen on the form -> PAN entity letters that make sense
EXPECTED_PAN_ENTITY = {"Sole proprietorship": {"P", "H"}, "Partnership": {"F"}, "LLP": {"F"},
                       "Private limited company": {"C"}}


def normalize(gstin):
    return re.sub(r"\s+", "", (gstin or "")).upper()


def checksum_char(first14):
    """GSTIN check character (base-36 weighted sum, weights 1 and 2 alternating)."""
    total = 0
    for i, ch in enumerate(first14):
        product = CHARS.index(ch) * (1 if i % 2 == 0 else 2)
        total += product // 36 + product % 36
    return CHARS[(36 - total % 36) % 36]


def make_gstin(state_code, pan, entity_no="1"):
    """Build a structurally valid GSTIN (used for synthetic demo data and tests)."""
    base = f"{state_code}{pan}{entity_no}Z"
    return base + checksum_char(base)


def validate(gstin):
    """Phase 1 checks on the number alone. Returns a dict describing every check."""
    g = normalize(gstin)
    out = {"gstin": g, "provided": bool(g), "format_ok": False, "state_ok": False, "state_code": g[:2] or None,
           "state_name": None, "pan": None, "pan_ok": False, "entity_code": None, "entity_label": None,
           "checksum_ok": False, "expected_check": None, "valid": False, "errors": []}
    if not g:
        return out
    if len(g) != 15:
        out["errors"].append(f"A GSTIN has 15 characters; this has {len(g)}.")
        return out
    if not GSTIN_RE.match(g):
        out["errors"].append("The characters do not follow the GSTIN pattern (2 digits, 5 letters, 4 digits, 1 letter, "
                             "1 letter or digit, Z, 1 check character).")
    else:
        out["format_ok"] = True
    code = g[:2]
    out["state_name"] = STATES.get(code)
    out["state_ok"] = code in STATES
    if not out["state_ok"]:
        out["errors"].append(f"State code {code} is not a GST state code.")
    pan = g[2:12]
    out["pan"] = pan
    out["pan_ok"] = bool(PAN_RE.match(pan))
    if out["pan_ok"]:
        out["entity_code"] = pan[3]
        out["entity_label"] = PAN_ENTITY.get(pan[3])
        if out["entity_label"] is None:
            out["pan_ok"] = False
            out["errors"].append(f"The 4th PAN character '{pan[3]}' is not a known taxpayer type.")
    else:
        out["errors"].append("The embedded PAN (characters 3 to 12) is not in PAN format.")
    if all(c in CHARS for c in g):
        out["expected_check"] = checksum_char(g[:14])
        out["checksum_ok"] = out["expected_check"] == g[14]
        if not out["checksum_ok"]:
            out["errors"].append(f"The check character should be {out['expected_check']} but is {g[14]}, "
                                 "so the number was mistyped or is not a real GSTIN.")
    out["valid"] = out["format_ok"] and out["state_ok"] and out["pan_ok"] and out["checksum_ok"]
    return out


def pan_matches_business_type(info, business_type):
    """True / False, or None when the business type carries no expectation."""
    expected = EXPECTED_PAN_ENTITY.get(business_type)
    if not expected or not info.get("entity_code"):
        return None
    return info["entity_code"] in expected


def states_in_text(text):
    """GST state names found in an address (used to compare the GSTIN state with the address)."""
    t = (text or "").lower()
    return sorted({code for code, name in STATES.items() if code not in ("97", "99") and name.lower() in t})
