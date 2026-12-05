"""Turn OCR rows into named fields, and compare values. Deterministic rules only."""
import re
import unicodedata
from datetime import date, datetime
from difflib import SequenceMatcher

LABELS = {
    "business_name": r"(?:business|trade|firm|company|taxpayer|legal)\s*name",
    "registration_number": r"(?:registration|reg\.?|licen[cs]e|certificate)\s*(?:no|number|num|#)\.?",
    "address": r"(?:registered\s+|business\s+)?address|principal\s+place(?:\s+of\s+business)?",
    "owner_name": r"(?:owner|card\s*holder|holder|full|applicant|seller|proprietor|partner|director)?\s*name",
    "id_number": r"id\s*(?:number|no|num)\.?",
    "business_type": r"business\s*type|type\s+of\s+(?:business|firm)",
    "issue_date": r"date\s*of\s*issue|issued\s*(?:on|date)?",
    "expiry_date": r"valid\s*(?:until|upto|up\s*to|till|through)|expir(?:y|es)(?:\s*date)?",
    "date_of_birth": r"date\s*of\s*birth|dob",
}
_ORDER = ["business_type", "business_name", "registration_number", "address", "id_number",
          "issue_date", "expiry_date", "date_of_birth", "owner_name"]
_LABEL_RES = {k: re.compile(rf"^\s*(?:{LABELS[k]})\b\s*[:\-|]?\s*(.*)$", re.I) for k in LABELS}
_STOP_WORDS = ("stamp", "authority", "page ", "synthetic sample", "not an official")

DOC_TYPES = {
    "registration": r"certificate\s+of\s+(?:business\s+)?registration|business\s+registration|certificate\s+of\s+incorporation",
    "identity": r"identity\s+card|id\s+card|identity\s+document|driving\s+licen[cs]e|passport|voter",
    "supporting": r"tax\s+registration|tax\s+certificate|gst|taxpayer|trade\s+licen[cs]e|bank\s+statement|udyam|shop\s+(?:and|&)\s+establishment",
}
EXPECTED_TYPE = {"business_registration": "registration", "identity": "identity", "supporting": "supporting"}

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def match_label(text, label_res=None, order=None):
    label_res = label_res or _LABEL_RES
    for key in (order or _ORDER):
        m = label_res[key].match(text)
        if m:
            rest = m.group(1).strip(" :|-.")
            return key, rest
    return None, text


def detect_doc_types(text):
    return [k for k, rx in DOC_TYPES.items() if re.search(rx, text, re.I)]


def compile_labels(labels):
    return {k: re.compile(rf"^\s*(?:{labels[k]})\b\s*[:\-|]?\s*(.*)$", re.I) for k in labels}


def parse_fields(rows, labels=None, order=None, wraps=None):
    """rows -> {field: {"value", "confidence"}} (first occurrence wins).
    `labels`, `order` and `wraps` let other document types (e.g. a GST certificate) reuse this reader."""
    label_res = compile_labels(labels) if labels else _LABEL_RES
    order = order or _ORDER
    wraps = wraps or {"address": 2, "business_name": 1}
    wrap_key = next((k for k in wraps if "address" in k), "address")
    fields, last, value_x, cont = {}, None, None, 0
    for row in rows:
        cells = row["cells"]
        first = cells[0]["t"]
        key, rest = match_label(first, label_res, order)
        value_cells = cells[1:]
        if key and not rest and value_cells:
            value = " ".join(c["t"] for c in value_cells)
            conf = sum(c["conf"] for c in value_cells) / len(value_cells)
            vx = value_cells[0]["x"]
        elif key:
            value, conf, vx = rest or " ".join(c["t"] for c in value_cells), \
                sum(c["conf"] for c in cells) / len(cells), None
        else:
            key2, rest2 = match_label(" ".join(c["t"] for c in cells), label_res, order)
            if key2 and rest2:
                key, value, conf, vx = key2, rest2, sum(c["conf"] for c in cells) / len(cells), None
            else:
                # a long address or business name may wrap onto the next line
                text = " ".join(c["t"] for c in cells)
                limit = wraps.get(last)
                if (limit is not None and cont < limit and len(cells) == 2 and value_x is not None
                        and cells[1]["x"] is not None and abs(cells[1]["x"] - value_x) <= 60
                        and last in fields and not any(w in text.lower() for w in _STOP_WORDS)):
                    # the LABEL wrapped too ("Address of Principal" / "Place of Business"): use the value cell
                    fields[last]["value"] += " " + cells[1]["t"]
                    cont += 1
                    continue
                ok = limit is not None and cont < limit and len(cells) == 1 \
                    and not any(w in text.lower() for w in _STOP_WORDS)
                if ok and value_x is not None and cells[0]["x"] is not None:
                    ok = abs(cells[0]["x"] - value_x) <= 60
                elif ok:   # no geometry (text PDF): fall back to a simple shape test
                    ok = bool(re.search(r"\d|,", text)) if "address" in last else text.startswith("(")
                if ok and last in fields:
                    fields[last]["value"] += " " + text
                    cont += 1
                else:
                    last = None
                continue
        value = re.sub(r"\s+", " ", value).strip(" :|-")
        if value and key not in fields:
            fields[key] = {"value": value, "confidence": round(conf, 3)}
        last, value_x, cont = key, vx, 0
    if "registration_number" in fields and labels is None:
        m = re.search(r"[A-Za-z0-9][A-Za-z0-9\-/]{3,}", fields["registration_number"]["value"])
        fields["registration_number"]["value"] = (m.group(0) if m else fields["registration_number"]["value"]).upper()
    return fields


def parse_date(s):
    if not s:
        return None
    t = s.strip().lower().replace(",", " ")
    t = re.sub(r"\s+", " ", t)
    for attempt in (t, re.sub(r"(?<=\d)[o](?=\d|\b)|(?<=\b)[o](?=\d)", "0", t)):
        m = re.search(r"(\d{1,2})[\s\-/.]*([a-z]{3,9})[\s\-/.]*(\d{4})", attempt)
        if m and m.group(2)[:3] in MONTHS:
            try:
                return date(int(m.group(3)), MONTHS[m.group(2)[:3]], int(m.group(1)))
            except ValueError:
                pass
        m = re.search(r"(\d{1,2})[\-/.](\d{1,2})[\-/.](\d{4})", attempt)
        if m:
            try:
                return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
            except ValueError:
                pass
        m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", attempt)
        if m:
            try:
                return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            except ValueError:
                pass
    return None


# ----------------------------------------------------------- comparison helpers
def prep(s):
    """Lower-case, drop punctuation. Digits misread as letters (o/O->0, l/I->1) are
    aligned inside tokens that contain digits. The same transform is applied to both
    sides, so it only helps genuine OCR slips."""
    toks = re.split(r"[\s,;:/\-.]+", s or "")
    out = []
    for t in toks:
        if len(re.findall(r"\d", t)) >= 2:
            t = re.sub(r"[oO]", "0", t); t = re.sub(r"[lI]", "1", t)
        out.append(t)
    return re.sub(r"[^a-z0-9]", "", "".join(out).lower())


def similarity(a, b):
    a, b = prep(a), prep(b)
    if not a or not b:
        return 0.0
    return round(SequenceMatcher(None, a, b).ratio(), 3)


_HONORIFICS = {"mr", "mrs", "ms", "miss", "dr", "shri", "smt", "prof"}


def normalize_name(s):
    """Normalize a person or entity name: Unicode NFKC, lowercase, strip punctuation, collapse spaces."""
    text = unicodedata.normalize("NFKC", s or "")
    text = re.sub(r"[^a-z0-9\s]", " ", text.lower())
    toks = text.split()
    if len(toks) > 1 and toks[0] in _HONORIFICS:
        toks = toks[1:]
    return " ".join(toks)


def compare_names(entered, extracted):
    """Compare seller-entered name against OCR-extracted name with normalization and three-band fuzzy matching."""
    if not extracted or not normalize_name(extracted):
        return "missing", None, "This value was not found in the document."
    ta = normalize_name(entered).split()
    tb = normalize_name(extracted).split()
    if not ta or not tb:
        return "mismatch", 0.0, "Name could not be compared."
    if ta == tb or sorted(ta) == sorted(tb):
        exact_raw = (entered or "").strip() == (extracted or "").strip()
        msg = "Values match." if exact_raw else "Values match (case, spacing, or formatting differences normalized)."
        return "match", 1.0, msg

    sim = name_similarity(entered, extracted)
    # Single-letter initials (e.g. 'Ananya R' vs 'Ananya Rao') or uncertain OCR slips (e.g. 'Ananya R0')
    # should be reviewed by an administrator rather than auto-matched.
    has_initial_only = any(len(t) == 1 for t in ta) != any(len(t) == 1 for t in tb)
    if sim >= 0.92 and not has_initial_only:
        return "match", sim, "Values match (minor OCR differences ignored)."
    if sim >= 0.75:
        return "review_required", sim, "Name is similar to the document, but minor OCR differences need administrator review."
    return "mismatch", sim, "Values are clearly different."


def compare_values(kind, entered, extracted):
    """Return (status, similarity, explanation) for one field."""
    if kind == "owner_name":
        return compare_names(entered, extracted)
    if not extracted:
        return "missing", None, "This value was not found in the document."
    sim = similarity(entered, extracted)
    if kind == "registration_number":
        if prep(entered) == prep(extracted):
            return "match", 1.0, "Registration number matches exactly."
        if sim >= 0.88:
            return "mismatch", sim, "Numbers differ by one or two characters. This may be an OCR slip; check the document by eye."
        return "mismatch", sim, "Registration number differs from the one entered."
    need = 0.88 if kind == "address" else 0.92
    if sim >= need:
        return "match", sim, "Values match" + (" (small OCR differences ignored)." if sim < 1 else ".")
    if sim >= 0.75:
        return "mismatch", sim, "Values are similar but not the same. Check spelling and punctuation by eye."
    return "mismatch", sim, "Values are clearly different."


def name_similarity(a, b):
    """Person and business names: case-, spacing-, punctuation-, word-order-, and initial-tolerant."""
    ta = normalize_name(a).split()
    tb = normalize_name(b).split()
    if not ta or not tb:
        return 0.0
    if ta == tb or sorted(ta) == sorted(tb):
        return 1.0
    ordered_ratio = SequenceMatcher(None, " ".join(ta), " ".join(tb)).ratio()
    sorted_ratio = SequenceMatcher(None, " ".join(sorted(ta)), " ".join(sorted(tb))).ratio()
    ratio = max(ordered_ratio, sorted_ratio)
    short, long_ = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    pool, hits = list(long_), 0
    for t in short:
        for u in pool:
            if t == u or (len(t) == 1 and u.startswith(t)) or (len(u) == 1 and t.startswith(u)):
                pool.remove(u); hits += 1; break
    initials = 0.92 * hits / max(len(short), 1) if hits == len(short) and len(long_) - len(short) <= 1 else 0.0
    return round(max(ratio, initials), 3)


_LEGAL_FORM_WORDS = {"private", "pvt", "limited", "ltd", "llp", "opc", "company", "co"}


def business_name_similarity(a, b):
    """Like name_similarity, but 'Pvt Ltd', 'Private Limited', 'LLP' etc. are ignored, because a company's
    registered name carries them and the shop name people type usually does not."""
    def strip(x):
        toks = [t for t in re.sub(r"[^a-z0-9 ]", " ", (x or "").lower()).split() if t]
        kept = [t for t in toks if t not in _LEGAL_FORM_WORDS]
        return " ".join(kept or toks)
    return name_similarity(strip(a), strip(b))
