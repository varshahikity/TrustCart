"""Safe handling of uploaded documents."""
import hashlib
import os
import uuid

SIGNATURES = {
    "pdf": (b"%PDF-",),
    "png": (b"\x89PNG\r\n\x1a\n",),
    "jpg": (b"\xff\xd8\xff",),
    "jpeg": (b"\xff\xd8\xff",),
}


class UploadError(ValueError):
    pass


def validate_upload(file_storage, max_bytes, label="File"):
    """Return (data, ext, original_name). Raises UploadError with a friendly message."""
    if file_storage is None or not file_storage.filename:
        raise UploadError(f"{label} is required.")
    original = os.path.basename(file_storage.filename)
    ext = original.rsplit(".", 1)[-1].lower() if "." in original else ""
    if ext not in SIGNATURES:
        raise UploadError(f"{label}: only PDF, JPG or PNG files are accepted.")
    data = file_storage.read(max_bytes + 1)
    if not data:
        raise UploadError(f"{label}: the file is empty.")
    if len(data) > max_bytes:
        raise UploadError(f"{label}: file is larger than {max_bytes // (1024 * 1024)} MB.")
    if not any(data.startswith(sig) for sig in SIGNATURES[ext]):
        raise UploadError(f"{label}: file content does not match its extension.")
    return data, ext, original[:120]


def store_file(data, ext, directory):
    """Save under a random name (never the user's filename). Returns (stored_name, sha256)."""
    os.makedirs(directory, exist_ok=True)
    name = f"{uuid.uuid4().hex}.{ext}"
    with open(os.path.join(directory, name), "wb") as fh:
        fh.write(data)
    return name, hashlib.sha256(data).hexdigest()
