"""Card images, cached on disk after the first view so they work offline."""

import logging
import threading

import httpx
from django.conf import settings

from .scryfall import ScryfallClient, ScryfallError

log = logging.getLogger(__name__)


_shared, _lock = None, threading.Lock()


def _client():
    """One client for every picture: it keeps its connections open, and opening one takes longer than the download."""
    global _shared
    with _lock:
        if _shared is None:
            _shared = ScryfallClient(timeout=20)
        return _shared


def cache_path(printing, size, face):
    sid = str(printing.scryfall_id)
    return settings.DATA_DIR / "images" / size / sid[:2] / f"{sid}-{face}.jpg"


def get_image(printing, size, face, client=None):
    """Return the cached image path, downloading it first if needed. None if unavailable."""
    path = cache_path(printing, size, face)
    if path.exists():
        return path
    url = printing.image_url(size, face)
    if not url:
        return None
    try:
        content = (client or _client()).fetch_image(url)
    except (ScryfallError, httpx.HTTPError, OSError) as exc:
        log.warning("Could not fetch image for %s: %s", printing.pk, exc)
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{threading.get_ident()}.part")  # two pages can ask for one picture at once
    tmp.write_bytes(content)
    try:
        tmp.replace(path)
    except PermissionError:  # Windows: someone is reading the same picture, saved a moment ago
        tmp.unlink(missing_ok=True)
        if not path.exists():
            raise
    return path
