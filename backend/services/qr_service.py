"""Opaque order-verification tokens and QR codes.

The QR holds only  <APP_BASE_URL>/verify/<random token>.  The database stores the SHA-256 hash of
the token, never the token itself, and the QR contains no customer data.
"""
import hashlib
import os
import re
import secrets
from urllib.parse import urlparse

TOKEN_RE = re.compile(r"^[A-Za-z0-9_\-]{20,64}$")


def new_token():
    return secrets.token_urlsafe(24)  # 192 bits of randomness


def hash_token(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def verify_url(base_url, token):
    return f"{base_url.rstrip('/')}/verify/{token}"


def make_qr_png(url, path):
    import qrcode
    os.makedirs(os.path.dirname(path), exist_ok=True)
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=10, border=4)
    qr.add_data(url)
    qr.make(fit=True)
    qr.make_image(fill_color="black", back_color="white").save(path)


def allowed_hosts(base_url):
    p = urlparse(base_url)
    hosts = {p.netloc.lower()}
    if (p.hostname or "").lower() in ("127.0.0.1", "localhost"):
        port = f":{p.port}" if p.port else ""
        hosts |= {f"127.0.0.1{port}", f"localhost{port}"}
    return hosts


def parse_payload(text, base_url):
    """Return (token, None) or (None, friendly_error). Works on scanned text or pasted input."""
    text = (text or "").strip()
    if not text or len(text) > 400:
        return None, "That does not look like a TrustCart QR code."
    if re.match(r"^https?://", text, re.I):
        u = urlparse(text)
        if u.netloc.lower() not in allowed_hosts(base_url):
            return None, "This QR code points to a different website, so it is not a TrustCart package code."
        m = re.match(r"^/verify/([^/?#]+)/?$", u.path)
        if not m or not TOKEN_RE.match(m.group(1)):
            return None, "This is a TrustCart link, but not a package verification code."
        return m.group(1), None
    return None, "This is not a TrustCart verification code (it is not a TrustCart web link)."


def error_kind(message):
    """Map a parse_payload error to an issue type used by the 'report a problem' form."""
    return "wrong_website" if "different website" in (message or "") else "code_not_recognised"


def decode_image(data):
    """Decode a QR code from image bytes with OpenCV. Returns the text or None.

    OpenCV's default detector misses roughly 1 in 200 perfectly clean codes, so several detectors are tried
    on a few versions of the picture (original, with extra white margin, enlarged, reduced, high-contrast)."""
    import cv2
    import numpy as np
    img = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        return None
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    detectors = [cv2.QRCodeDetector()]
    if hasattr(cv2, "QRCodeDetectorAruco"):          # more tolerant; OpenCV 4.8 and newer
        detectors.append(cv2.QRCodeDetectorAruco())

    def variants():
        for scale in (1.0, 2.0, 0.5):
            g = gray if scale == 1.0 else cv2.resize(gray, None, fx=scale, fy=scale,
                                                     interpolation=cv2.INTER_CUBIC if scale > 1 else cv2.INTER_AREA)
            yield g
            yield cv2.copyMakeBorder(g, 40, 40, 40, 40, cv2.BORDER_CONSTANT, value=255)
        yield cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 10)

    for view in variants():
        for det in detectors:
            try:
                text, _pts, _ = det.detectAndDecode(view)
                if text:
                    return text
            except cv2.error:
                continue
    return None
