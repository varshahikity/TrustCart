"""Official GST record sources.

 * manual: the administrator opens the official GST taxpayer search, finds the GSTIN, and enters what the
   portal shows (see the admin seller page). No automation touches the portal.
 * api:    a lookup through an authorised provider (a GSP) for which you hold an API key. Providers differ in
   URL and response layout, so the URL, headers and a field map come from configuration. This adapter has
   only been exercised against a local test server, not against any real provider.

Nothing here bypasses a CAPTCHA or scrapes a protected page. A failed lookup is reported as a failure
(verification pending), never as evidence that the seller is fake.
"""
import json
import re
import urllib.error
import urllib.request

FIELDS = ("legal_name", "trade_name", "constitution", "principal_address", "state", "status", "registration_date")


def configured(cfg):
    return (cfg.get("GST_PROVIDER") == "api" and "{gstin}" in (cfg.get("GST_API_URL") or "")
            and bool(cfg.get("GST_API_KEY")) and bool(_field_map(cfg)))


def _field_map(cfg):
    try:
        m = json.loads(cfg.get("GST_API_FIELD_MAP") or "{}")
    except ValueError:
        return {}
    return m if isinstance(m, dict) and (m.get("legal_name") or m.get("trade_name")) and m.get("status") else {}


def _dig(data, path):
    cur = data
    for part in (path or "").split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    if isinstance(cur, dict):
        cur = ", ".join(str(v) for v in cur.values() if v)
    return None if cur is None else str(cur).strip() or None


def lookup(cfg, gstin, opener=None):
    """Returns (record dict, None) or (None, short error message)."""
    if not configured(cfg):
        return None, "No GST API is configured. Enter the official record by hand from the GST taxpayer search."
    if not re.fullmatch(r"[0-9A-Z]{15}", gstin or ""):
        return None, "The GSTIN is not in a form that can be looked up."
    url = cfg["GST_API_URL"].replace("{gstin}", gstin)
    req = urllib.request.Request(url, headers={
        cfg["GST_API_KEY_HEADER"]: cfg["GST_API_KEY_PREFIX"] + cfg["GST_API_KEY"], "Accept": "application/json"})
    try:
        with (opener or urllib.request.urlopen)(req, timeout=cfg["GST_API_TIMEOUT"]) as resp:
            body = resp.read(1_000_000)
    except urllib.error.HTTPError as exc:
        return None, f"The GST service answered with an error (HTTP {exc.code})."
    except (urllib.error.URLError, TimeoutError, OSError):
        return None, "The GST service could not be reached (offline or timed out)."
    try:
        data = json.loads(body)
    except ValueError:
        return None, "The GST service returned something that is not JSON."
    fmap = _field_map(cfg)
    rec = {f: _dig(data, fmap.get(f)) for f in FIELDS}
    if not (rec["legal_name"] or rec["trade_name"]) or not rec["status"]:
        return None, "The GST service answered, but not with the expected fields. Check GST_API_FIELD_MAP."
    rec.update(gstin=gstin, source="api", source_name="GST API", source_url=cfg["GST_API_URL"].split("{")[0])
    return rec, None
