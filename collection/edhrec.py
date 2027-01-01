"""What other players run with a commander, from EDHREC's public commander pages.

Fetched for a deck's popular cards, its plan and its synergy score, cached in DATA_DIR/edhrec for a week, and read
offline after that.
Nothing about the user is sent: the request names only the commander or the theme.
"""

import json
import re
import time

import httpx
from django.conf import settings

BASE = "https://json.edhrec.com/pages/commanders/{slug}.json"
TAG_BASE = "https://json.edhrec.com/pages/tags/{slug}.json"
MAX_AGE = 7 * 24 * 3600


class LookupFailed(Exception):
    pass


def slug(names):
    """EDHREC's page name: front faces, lower case, punctuation dropped; partners joined alphabetically."""
    parts = []
    for name in names:
        front = name.split(" // ")[0].lower()
        front = re.sub(r"['’,.!?]", "", front)
        parts.append(re.sub(r"[^a-z0-9]+", "-", front).strip("-"))
    return "-".join(sorted(parts))


def _path(page):
    return settings.DATA_DIR / "edhrec" / f"{page.replace('/', '--')}.json"


def fetch(names, transport=None, refresh=False):
    """The commander page's JSON and when it was fetched, from the cache when it's fresh enough."""
    page = slug(names)
    return _fetch(page, BASE.format(slug=page), transport, refresh)


def fetch_theme(names, theme, transport=None):
    """The page of one theme played with a commander. EDHREC has none when hardly anyone plays it."""
    page = f"{slug(names)}/{theme}"
    return _fetch(page, BASE.format(slug=page), transport)


def fetch_tag(theme, transport=None, refresh=False):
    """The page of a theme over all commanders: its cards and its most played commanders."""
    return _fetch(f"tags/{theme}", TAG_BASE.format(slug=theme), transport, refresh)


def _fetch(page, url, transport=None, refresh=False):
    path = _path(page)

    def saved():
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("no_page"):
            raise LookupFailed("EDHREC has no such page")
        return data, path.stat().st_mtime

    if path.exists() and not refresh and time.time() - path.stat().st_mtime < MAX_AGE:
        return saved()
    try:
        with httpx.Client(transport=transport, timeout=20, headers={"User-Agent": settings.SCRYFALL_USER_AGENT, "Accept": "application/json"}) as http:
            response = http.get(url, follow_redirects=True)
        missing = response.status_code in (403, 404)
        if not missing:
            response.raise_for_status()
        data = {"no_page": True} if missing else response.json()
    except (httpx.HTTPError, ValueError) as exc:
        if path.exists():  # offline or blocked: an old copy beats nothing
            return saved()
        raise LookupFailed(str(exc)) from exc
    if missing and "/" not in page:  # a commander's own page: don't remember the refusal
        if path.exists():
            return saved()
        raise LookupFailed("EDHREC has no such page")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return saved()


def themes(data):
    """[{name, slug, count}]: the themes people play with a commander, most played first."""
    links = (data.get("panels") or {}).get("taglinks") or []
    return [{"name": t["value"], "slug": t["slug"], "count": t.get("count") or 0} for t in links if t.get("slug") and t.get("value")]


def card_lists(data):
    """[(heading, [{name, decks, of, share, synergy}])] in EDHREC's order."""
    lists = []
    for block in data.get("container", {}).get("json_dict", {}).get("cardlists", []):
        rows = []
        for view in block.get("cardviews", []):
            decks, of = view.get("num_decks") or 0, view.get("potential_decks") or 0
            rows.append({
                "name": view.get("name", ""),
                "decks": decks,
                "of": of,
                "share": round(decks / of * 100) if of else None,
                "synergy": round((view.get("synergy") or 0) * 100),
            })
        if rows:
            lists.append((block.get("header", ""), rows))
    return lists
