"""Text extraction from uploaded documents.

Order of work for a PDF:   embedded text (pypdf)  ->  rasterise (pypdfium2) + OCR
Order of work for an image: validate with Pillow  ->  OCR

Engines: RapidOCR (pip only, models bundled) or Tesseract (needs the Tesseract program).
Nothing here decides whether a document is genuine; it only reads text.
"""
import os
import re
import threading
from dataclasses import dataclass, field

MAX_PAGES = 4
MAX_PIXELS = 40_000_000
MIN_ALNUM_CHARS = 20
MIN_MEAN_CONFIDENCE = 0.50

_lock = threading.Lock()
_rapid = None


@dataclass
class OcrResult:
    status: str                         # done | unreadable | unsupported | failed
    rows: list = field(default_factory=list)   # [{"cells": [{"t","x","conf"}], "y": float}]
    text: str = ""
    confidence: float = None
    engine: str = ""
    pages: int = 0
    error: str = ""


def _rapid_engine():
    global _rapid
    if _rapid is None:
        from rapidocr_onnxruntime import RapidOCR
        _rapid = RapidOCR()
    return _rapid


def available_engines(cfg=None):
    cfg = cfg or {}
    found = []
    try:
        import rapidocr_onnxruntime  # noqa: F401
        found.append("rapidocr")
    except Exception:
        pass
    try:
        import pytesseract
        if cfg.get("TESSERACT_CMD"):
            pytesseract.pytesseract.tesseract_cmd = cfg["TESSERACT_CMD"]
        pytesseract.get_tesseract_version()
        found.append("tesseract")
    except Exception:
        pass
    return found


def choose_engine(cfg):
    wanted = (cfg.get("OCR_ENGINE") or "auto").lower()
    found = available_engines(cfg)
    if wanted != "auto":
        return wanted if wanted in found else None
    return found[0] if found else None


# ------------------------------------------------------------------ engines
def _ocr_rapid(img):
    import numpy as np
    with _lock:
        result, _ = _rapid_engine()(np.array(img))
    items = []
    for box, text, conf in (result or []):
        xs = [p[0] for p in box]; ys = [p[1] for p in box]
        items.append({"t": str(text).strip(), "x": min(xs), "y": (min(ys) + max(ys)) / 2,
                      "h": max(ys) - min(ys), "conf": float(conf)})
    items = [i for i in items if i["t"]]
    items.sort(key=lambda i: i["y"])
    rows, cur = [], []
    for it in items:
        if cur and abs(it["y"] - cur[0]["y"]) > 0.55 * max(i["h"] for i in cur):
            rows.append(cur); cur = []
        cur.append(it)
    if cur:
        rows.append(cur)
    out = []
    for r in rows:
        r.sort(key=lambda i: i["x"])
        out.append({"cells": [{"t": i["t"], "x": i["x"], "conf": i["conf"]} for i in r],
                    "y": sum(i["y"] for i in r) / len(r)})
    return out


def _ocr_tesseract(img, cfg):
    import pytesseract
    if cfg.get("TESSERACT_CMD"):
        pytesseract.pytesseract.tesseract_cmd = cfg["TESSERACT_CMD"]
    data = pytesseract.image_to_data(img, config="--psm 6", output_type=pytesseract.Output.DICT)
    lines = {}
    for i, word in enumerate(data["text"]):
        word = word.strip()
        try:
            conf = float(data["conf"][i])
        except (TypeError, ValueError):
            conf = -1
        if not word or conf < 0:
            continue
        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        lines.setdefault(key, []).append((data["left"][i], data["top"][i], word, conf / 100.0))
    rows = []
    for words in lines.values():
        words.sort()
        rows.append({"cells": [{"t": " ".join(w[2] for w in words), "x": words[0][0],
                                "conf": sum(w[3] for w in words) / len(words)}],
                     "y": sum(w[1] for w in words) / len(words)})
    rows.sort(key=lambda r: r["y"])
    return rows


def _ocr_image(img, engine, cfg):
    return _ocr_rapid(img) if engine == "rapidocr" else _ocr_tesseract(img, cfg)


def _finish(rows, engine, pages, method_note=""):
    text = "\n".join(" | ".join(c["t"] for c in r["cells"]) for r in rows)
    confs = [c["conf"] for r in rows for c in r["cells"] if c.get("conf") is not None]
    mean = sum(confs) / len(confs) if confs else None
    alnum = len(re.sub(r"[^A-Za-z0-9]", "", text))
    if not rows or alnum < MIN_ALNUM_CHARS or (mean is not None and mean < MIN_MEAN_CONFIDENCE):
        return OcrResult("unreadable", rows, text, mean, engine, pages,
                         "The document could not be read reliably (blurry, empty or too small). Ask for a clearer copy.")
    return OcrResult("done", rows, text, mean, engine + method_note, pages)


# ------------------------------------------------------------------ public API
def extract(path, cfg):
    """Read a stored document. Never raises; returns an OcrResult describing what happened."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(8)
    except OSError as exc:
        return OcrResult("failed", error=f"File could not be opened: {exc.__class__.__name__}")
    try:
        if head.startswith(b"%PDF-"):
            return _extract_pdf(path, cfg)
        if head.startswith(b"\x89PNG") or head.startswith(b"\xff\xd8\xff"):
            return _extract_image(path, cfg)
    except Exception as exc:  # processing must never crash the request
        return OcrResult("failed", error=f"Processing error ({exc.__class__.__name__}).")
    return OcrResult("unsupported", error="Unsupported file type. Only PDF, PNG and JPG are processed.")


def _extract_image(path, cfg):
    from PIL import Image, ImageOps
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    try:
        with Image.open(path) as im:
            im.verify()
        with Image.open(path) as im:
            img = ImageOps.exif_transpose(im).convert("RGB")
    except Exception:
        return OcrResult("failed", error="The image is corrupted or cannot be opened.")
    engine = choose_engine(cfg)
    if not engine:
        return OcrResult("failed", error="No OCR engine is installed. See the README (RapidOCR or Tesseract).")
    if max(img.size) > 3200:
        img.thumbnail((3200, 3200))
    return _finish(_ocr_image(img, engine, cfg), engine, 1)


def _extract_pdf(path, cfg):
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError
    try:
        reader = PdfReader(path, strict=False)
        if reader.is_encrypted and not reader.decrypt(""):
            return OcrResult("failed", error="The PDF is password-protected and cannot be read.")
        n_pages = len(reader.pages)
        texts = [(p.extract_text() or "") for p in reader.pages[:MAX_PAGES]]
    except (PdfReadError, ValueError, KeyError, OSError):
        return OcrResult("failed", error="The PDF is corrupted or cannot be opened.")

    joined = "\n".join(texts)
    if len(re.sub(r"\s", "", joined)) >= 40:  # real embedded text
        rows = [{"cells": [{"t": ln.strip(), "x": None, "conf": 1.0}], "y": i}
                for i, ln in enumerate(joined.splitlines()) if ln.strip()]
        return _finish(rows, "pdf-text", n_pages)

    # scanned PDF: rasterise then OCR
    engine = choose_engine(cfg)
    if not engine:
        return OcrResult("failed", error="No OCR engine is installed. See the README (RapidOCR or Tesseract).")
    try:
        import pypdfium2 as pdfium
        pdf = pdfium.PdfDocument(path)
        rows = []
        for i in range(min(len(pdf), MAX_PAGES)):
            img = pdf[i].render(scale=2.0).to_pil().convert("RGB")
            if max(img.size) > 3200:
                img.thumbnail((3200, 3200))
            rows += _ocr_image(img, engine, cfg)
    except Exception:
        return OcrResult("failed", error="The PDF pages could not be rendered for OCR.")
    return _finish(rows, engine, n_pages, " (scanned PDF)")
