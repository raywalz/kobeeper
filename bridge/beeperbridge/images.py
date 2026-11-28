"""Images in chats, fetched through Beeper and prepared for e-ink.

A chat view registers each image it shows; the device then fetches only those, by
id. Images are shrunk to the device's width and turned grayscale (Pillow if it's
installed, else ImageMagick, else the original bytes go out), which makes them far
smaller and faster to draw. Results are cached on disk.
"""

from __future__ import annotations

import html
import io
import logging
import shutil
import subprocess
import threading
from pathlib import Path

from . import render

log = logging.getLogger("beeperbridge.images")

DISK_ENTRIES = 400


class ImageError(Exception):
    def __init__(self, status: int, message: str):
        self.status = status
        super().__init__(message)


def _pillow():
    try:
        from PIL import Image, ImageOps
        return Image, ImageOps
    except ImportError:
        return None


def asset_url(att: dict) -> str | None:
    """The URL Beeper's assets/serve takes for an attachment (or a video's preview frame)."""
    if att.get("_poster"):
        src = att.get("posterImg") or ""
    else:
        src = att.get("id") if str(att.get("id") or "").startswith(("mxc://", "localmxc://")) else None
        src = src or att.get("srcURL") or att.get("id") or ""
    if not src:
        return None
    if src.startswith("/"):
        src = "file://" + src
    if src.startswith(("mxc://", "localmxc://", "file://")):
        return src
    return None  # an http(s) URL: Beeper can't serve it and the bridge doesn't fetch the web


class Images:
    def __init__(self, client, cache_dir: Path | None, converter: str | None = "auto"):
        self.client = client
        self.registry: dict[str, str] = {}  # id -> asset URL
        self.lock = threading.Lock()
        self.cache_dir = cache_dir
        if cache_dir:
            cache_dir.mkdir(parents=True, exist_ok=True)
        self.pillow = _pillow() if converter == "auto" else None
        if converter == "auto":
            converter = None if self.pillow else (shutil.which("magick") or shutil.which("convert"))
        self.converter = converter or None

    def ref(self, att: dict, alt: str) -> str | None:
        """HTML for an image in a chat view, or None to show a text placeholder."""
        url = asset_url(att)
        if not url:
            return None
        image_id = render.short_id(url)
        with self.lock:
            self.registry[image_id] = url
        alt_attr = html.escape(alt or "image")
        cls = ' class="sticker"' if att.get("isSticker") else ""
        return (f'<div class="img"><a href="bk:img:{image_id}">'
                f'<img{cls} src="bkimg:{image_id}" alt="{alt_attr}"/></a></div>')

    def known(self, image_id: str) -> bool:
        with self.lock:
            return image_id in self.registry

    def get(self, image_id: str, width: int) -> tuple[bytes, str]:
        """(bytes, content type), at most `width` pixels wide."""
        width = max(64, min(int(width), 4000))
        with self.lock:
            url = self.registry.get(image_id)
        if url is None:
            raise ImageError(404, "no such image (open its chat first)")
        cached = self._cached(image_id, width)
        if cached:
            return cached
        try:
            data, ctype = self.client.serve_asset(url)
        except Exception as e:
            raise ImageError(502, f"Beeper couldn't fetch the image: {e}") from None
        if not ctype.startswith("image/") and not data[:4] in (b"\x89PNG", b"GIF8", b"RIFF") \
                and not data[:3] == b"\xff\xd8\xff":
            raise ImageError(415, f"not an image ({ctype})")
        result = self.for_eink(data, ctype, width)
        self._store(image_id, width, result)
        return result

    # ---- conversion --------------------------------------------------------

    def for_eink(self, data: bytes, ctype: str, width: int) -> tuple[bytes, str]:
        if self.pillow:
            try:
                return self._with_pillow(data, width)
            except Exception as e:  # a format Pillow doesn't read: try ImageMagick, else send as is
                log.warning("Pillow couldn't convert an image (%s)", e)
                magick = shutil.which("magick") or shutil.which("convert")
                if magick:
                    return self._with_magick(magick, data, ctype, width)
                return data, ctype
        if self.converter:
            return self._with_magick(self.converter, data, ctype, width)
        return data, ctype

    def _with_pillow(self, data: bytes, width: int) -> tuple[bytes, str]:
        Image, ImageOps = self.pillow
        with Image.open(io.BytesIO(data)) as im:
            im.seek(0)  # animated GIF/WebP: the first frame
            im = ImageOps.exif_transpose(im)
            if im.mode in ("RGBA", "LA", "P"):
                im = im.convert("RGBA")
                white = Image.new("RGBA", im.size, (255, 255, 255, 255))
                im = Image.alpha_composite(white, im)
            im = im.convert("L")
            if im.width > width or im.height > width * 4:
                im.thumbnail((width, width * 4), Image.LANCZOS)
            out = io.BytesIO()
            im.save(out, "JPEG", quality=82, optimize=True)
        return out.getvalue(), "image/jpeg"

    def _with_magick(self, magick: str, data: bytes, ctype: str, width: int) -> tuple[bytes, str]:
        cmd = [magick, "-[0]", "-auto-orient", "-background", "white", "-flatten",
               "-resize", f"{width}x{width * 4}>", "-colorspace", "Gray", "-strip",
               "-quality", "82", "jpg:-"]
        try:
            out = subprocess.run(cmd, input=data, capture_output=True, timeout=30, check=True).stdout
        except (OSError, subprocess.SubprocessError) as e:
            log.warning("image conversion failed, sending the original: %s", e)
            return data, ctype
        return (out, "image/jpeg") if out else (data, ctype)

    # ---- disk cache --------------------------------------------------------

    def _path(self, image_id: str, width: int) -> Path | None:
        return self.cache_dir / f"{image_id}-{width}.img" if self.cache_dir else None

    def _cached(self, image_id: str, width: int) -> tuple[bytes, str] | None:
        p = self._path(image_id, width)
        if not p or not p.exists():
            return None
        raw = p.read_bytes()
        ctype, _, data = raw.partition(b"\n")
        p.touch()
        return data, ctype.decode()

    def _store(self, image_id: str, width: int, result: tuple[bytes, str]) -> None:
        p = self._path(image_id, width)
        if not p:
            return
        tmp = p.with_suffix(".part")
        tmp.write_bytes(result[1].encode() + b"\n" + result[0])
        tmp.replace(p)
        files = sorted(self.cache_dir.glob("*.img"), key=lambda f: f.stat().st_mtime)
        for old in files[:-DISK_ENTRIES]:
            old.unlink(missing_ok=True)
