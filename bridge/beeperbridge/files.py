"""PDFs in chats, passed to the device as they are.

A chat view registers each PDF it links (`bk:file:<id>`); the device downloads one
when it's tapped (GET /v1/file/<id>) and draws its pages with KOReader's own MuPDF.
Like images, only files in a chat the device has opened since the bridge started
are known.
"""

from __future__ import annotations

import threading

from . import render
from .images import asset_url


class FileError(Exception):
    def __init__(self, status: int, message: str):
        self.status = status
        super().__init__(message)


def is_pdf(att: dict) -> bool:
    mime = str(att.get("mimeType") or "").split(";")[0].strip().lower()
    name = str(att.get("fileName") or "").lower()
    return mime == "application/pdf" or name.endswith(".pdf")


def size_text(size) -> str:
    """'177 KB', '2.4 MB', or '' when unknown."""
    if not isinstance(size, (int, float)) or isinstance(size, bool) or size <= 0:
        return ""
    if size < 1024 * 1024:
        return f"{max(1, int(size) // 1024)} KB"
    return f"{size / (1024 * 1024):.1f} MB"


class Files:
    def __init__(self, client):
        self.client = client
        self.registry: dict[str, str] = {}  # id -> asset URL
        self.lock = threading.Lock()

    def ref(self, att: dict) -> str | None:
        """HTML linking a PDF for the device to open, or None (not a PDF, or Beeper can't serve it)."""
        if not is_pdf(att):
            return None
        url = asset_url(att)
        if not url:
            return None
        file_id = render.short_id(url)
        with self.lock:
            self.registry[file_id] = url
        name = render.esc(att.get("fileName") or "document.pdf")
        size = size_text(att.get("fileSize"))
        detail = f"PDF, {size}" if size else "PDF"
        return (f'<div class="file"><a href="bk:file:{file_id}">{name}'
                f'<br/><span class="fileinfo">{detail} · tap to open</span></a></div>')

    def get(self, file_id: str) -> tuple[bytes, str]:
        """(bytes, "application/pdf")."""
        with self.lock:
            url = self.registry.get(file_id)
        if url is None:
            raise FileError(404, "no such file (open its chat first)")
        try:
            data, _ctype = self.client.serve_asset(url)
        except Exception as e:
            raise FileError(502, f"Beeper couldn't fetch the file: {e}") from None
        if b"%PDF-" not in data[:1024]:
            raise FileError(415, "not a PDF")
        return data, "application/pdf"
