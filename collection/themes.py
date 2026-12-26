"""Deck themes to choose from: the ones EDHREC tags decks with, and every creature type in the card data."""

import json
import re
from dataclasses import dataclass

from django.conf import settings

from cards.models import Card

from . import edhrec

MAX_THEMES = 4  # more than this and a deck has no theme
IRREGULAR = {"Fungus": "Fungi", "Mouse": "Mice", "Ox": "Oxen", "Merfolk": "Merfolk", "Treefolk": "Treefolk", "Eldrazi": "Eldrazi",
             "Phyrexian": "Phyrexians", "Cyclops": "Cyclopes", "Pegasus": "Pegasi", "Octopus": "Octopuses", "Homunculus": "Homunculi"}


@dataclass
class Choice:
    name: str
    slug: str
    tribe: str = ""  # the creature type, when the theme is one
    count: int = 0  # decks that play it with this commander


def plural(kind):
    if kind in IRREGULAR:
        return IRREGULAR[kind]
    if kind.endswith("f") and not kind.endswith("ff"):
        return kind[:-1] + "ves"
    if re.search(r"[^aeiou]y$", kind):
        return kind[:-1] + "ies"
    return kind + ("es" if re.search(r"(s|x|ch|sh)$", kind) else "s")


_types, _known = {}, {}


def creature_kinds():
    """{plural, lower case: creature type}, reread when the number of cards changes."""
    n = Card.objects.count()
    if _types.get("n") != n:
        kinds = set()
        for line in Card.objects.filter(type_line__contains="Creature").values_list("type_line", flat=True):
            kinds.update(w for w in line.split(" // ")[0].partition("—")[2].split() if w[:1].isupper())
        # Letters only: a joke card has types such as "Biggest,".
        _types.update(n=n, kinds={plural(k).lower(): k for k in kinds if re.fullmatch(r"[^\W\d_]+(['’-][^\W\d_]+)*", k)})
    return _types["kinds"]


def known():
    """{name, lower case: Choice} of every theme on the EDHREC pages looked up so far."""
    folder = settings.DATA_DIR / "edhrec"
    stamp = tuple(sorted((p.name, p.stat().st_mtime) for p in folder.glob("*.json"))) if folder.exists() else ()
    if _known.get("stamp") != stamp:
        found = {}
        for name, _ in stamp:
            try:
                rows = edhrec.themes(json.loads((folder / name).read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
            for t in rows:
                found.setdefault(t["name"].lower(), (t["name"], t["slug"]))
        _known.update(stamp=stamp, themes=found)
    return _known["themes"]


def find(text):
    """The theme a player means by ``text``, or None. "vampire", "Vampires" and "vampires" are all the creature type."""
    key = " ".join((text or "").lower().split())
    if not key:
        return None
    kinds = creature_kinds()
    tribe = kinds.get(key) or next((k for k in kinds.values() if k.lower() == key), "")
    name = plural(tribe).lower() if tribe else key
    if name in known():
        name, slug = known()[name]
        return Choice(name, slug, tribe)
    if tribe:
        return Choice(plural(tribe), re.sub(r"[^a-z0-9]+", "-", plural(tribe).lower()).strip("-"), tribe)
    return None


def find_all(text):
    """(the themes in a list with commas, the names that aren't one)."""
    found, unknown = {}, []
    for part in (text or "").split(","):
        choice = find(part)
        if choice:
            found.setdefault(choice.slug, choice)
        elif part.strip():
            unknown.append(part.strip())
    return list(found.values()), unknown


def for_commander(names):
    """The themes people play with these commanders, most played first; empty when EDHREC can't say."""
    try:
        data, _ = edhrec.fetch(names)
    except edhrec.LookupFailed:
        return []
    kinds = creature_kinds()
    return [Choice(t["name"], t["slug"], kinds.get(t["name"].lower(), ""), t["count"]) for t in edhrec.themes(data)]


def all_names():
    """Every theme that can be typed in, for the suggestions list."""
    names = {name for name, _ in known().values()} | {plural(k) for k in creature_kinds().values()}
    return sorted(names, key=str.lower)
