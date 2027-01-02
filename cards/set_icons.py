"""Set symbols from Scryfall, kept on disk. Many sets share one (a set, its promos and its tokens), so files go by icon."""

import re

from django.conf import settings

from .models import Set
from .scryfall import ScryfallClient, ScryfallError


def icon_path(icon_url):
    name = icon_url.split("?")[0].rsplit("/", 1)[-1].removesuffix(".svg").lower()
    return settings.DATA_DIR / "sets" / f"{re.sub(r'[^a-z0-9]', '_', name)}.svg"


def fetch(icon_url, client):
    path = icon_path(icon_url)
    content = client.fetch_image(icon_url)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def fetch_missing(client=None, progress=None):
    """Download the symbols not here yet, so pages don't wait for them. Returns how many."""
    urls = {icon_path(u): u for u in Set.objects.exclude(icon_url="").values_list("icon_url", flat=True)}
    wanted = [u for path, u in urls.items() if not path.exists()]
    if wanted and progress:
        progress(f"Downloading {len(wanted)} set icons")
    own, done = client is None, 0
    client = client or ScryfallClient(timeout=20)
    try:
        for url in wanted:
            try:
                fetch(url, client)
                done += 1
            except ScryfallError:  # this one is missing; a page that needs it will try again
                continue
    finally:
        if own:
            client.close()
    return done
