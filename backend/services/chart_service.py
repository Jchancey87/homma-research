"""
services/chart_service.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Framework-agnostic chart image persistence.

Single public surface (one function, one validator, one constant):

    VALID_TAGS                       allowlist of valid chart tag strings
    validate_tags(tags) -> list      return tags NOT in the allowlist
    save_chart_image(blob,           write bytes to disk with a unique name
                      content_type,
                      filename, *,
                      ticker=None,
                      capture_date=None,
                      subfolder=None) -> str

No Flask FileStorage, no FastAPI UploadFile. Callers adapt their upload
type to (bytes, content_type, filename) and call this directly. Sync
function (blocking disk I/O); routers that need non-blocking behavior
should wrap calls in `asyncio.to_thread()`.

Originally extracted as RFC-004 QW-2 (handoff #014). Replaces the
near-duplicate [services/chart_service.py](file:///home/jackc/projects/homma-research/backend/services/chart_service.py) (Flask-style, now dead code)
and [fastapi_app/chart_service_shim.py](file:///home/jackc/projects/homma-research/backend/fastapi_app/chart_service_shim.py) (FastAPI-style, deleted).
"""
from __future__ import annotations

import os
import re
import uuid
from typing import List, Optional

from config import Config

_SAFE_SEGMENT_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _sanitize_segment(value: str) -> str:
    """Strip path separators and unsafe characters from filename/subfolder segments."""
    cleaned = _SAFE_SEGMENT_RE.sub("_", value.strip()).strip("._-")
    if not cleaned or ".." in cleaned:
        raise ValueError(f"Invalid path segment: {value!r}")
    return cleaned


def _has_valid_image_magic(blob: bytes, content_type: str) -> bool:
    """Verify leading magic bytes match the declared image MIME type."""
    if content_type == "image/png":
        return blob.startswith(b"\x89PNG\r\n\x1a\n")
    if content_type in ("image/jpeg", "image/jpg"):
        return blob.startswith(b"\xff\xd8\xff")
    if content_type == "image/webp":
        return len(blob) >= 12 and blob[:4] == b"RIFF" and blob[8:12] == b"WEBP"
    return False

VALID_TAGS: List[str] = [
    "gap-and-hold",
    "gap-and-fade",
    "breakout-clean",
    "breakout-whipsaw",
    "multi-day-runner",
    "sector-sympathy",
    "news-fresh",
    "news-stale",
    "halt-triggered",
    "failed-follow-through",
]


def validate_tags(tags: list) -> list:
    """Return any tags not in the allowlist (empty list = all valid)."""
    return [t for t in tags if t not in VALID_TAGS]


def _resolve_extension(filename: str) -> str:
    """Extract a whitelisted extension from the filename; default to 'png'."""
    ext = "png"
    if filename and "." in filename:
        raw_ext = filename.rsplit(".", 1)[-1].lower()
        if raw_ext in Config.ALLOWED_EXTENSIONS:
            ext = raw_ext
    return ext


def save_chart_image(
    blob: bytes,
    content_type: str,
    filename: str,
    *,
    ticker: Optional[str] = None,
    capture_date: Optional[str] = None,
    subfolder: Optional[str] = None,
    verify_magic: bool = False,
) -> str:
    """Validate and persist an uploaded chart image. Returns the full path.

    Args:
        blob: Raw image bytes (already read from the upload stream).
        content_type: MIME type from the upload (e.g. "image/png").
        filename: Original filename (used for extension resolution only).
        ticker: Optional ticker symbol — embedded in the saved filename.
        capture_date: Optional YYYY-MM-DD date — embedded in the filename.
        subfolder: Optional subdirectory under Config.STORAGE_PATH.

    Returns:
        Absolute filesystem path of the saved file.

    Raises:
        ValueError: On bad MIME type or oversized blob.
    """
    if content_type not in Config.ALLOWED_MIME_TYPES:
        raise ValueError(
            f"Invalid file type '{content_type}'. "
            f"Allowed: {sorted(Config.ALLOWED_MIME_TYPES)}"
        )

    if len(blob) > Config.MAX_UPLOAD_BYTES:
        raise ValueError("File exceeds 10 MB limit.")

    if verify_magic and not _has_valid_image_magic(blob, content_type):
        raise ValueError(f"File content does not match declared MIME type '{content_type}'.")

    ext = _resolve_extension(filename)

    safe_parts = []
    if ticker:
        safe_parts.append(_sanitize_segment(ticker))
    if capture_date:
        safe_parts.append(_sanitize_segment(capture_date))
    safe_parts.append(str(uuid.uuid4())[:8])
    final_filename = "_".join(safe_parts) + f".{ext}"

    storage_root = os.path.realpath(Config.STORAGE_PATH)
    save_dir = storage_root
    if subfolder:
        if ".." in subfolder or "/" in subfolder or "\\" in subfolder:
            raise ValueError("Invalid storage subfolder")
        safe_sub = _sanitize_segment(subfolder)
        save_dir = os.path.realpath(os.path.join(storage_root, safe_sub))
        if not save_dir.startswith(storage_root + os.sep):
            raise ValueError("Invalid storage subfolder")
    os.makedirs(save_dir, exist_ok=True)

    full_path = os.path.realpath(os.path.join(save_dir, final_filename))
    if not full_path.startswith(storage_root + os.sep):
        raise ValueError("Resolved chart path escapes storage root")
    with open(full_path, "wb") as fh:
        fh.write(blob)

    return full_path
