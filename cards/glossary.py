"""Every keyword in the game: what it means, what kind of word it is, and which cards have it.

Three sources. Scryfall's keyword lists (saved at each sync) say which keywords exist and of what kind. The cards say
which have them, and explain most in brackets. glossary_text.py explains the rest, in our own words.
"""

import json
import re
from collections import Counter, defaultdict

from django.conf import settings
from django.core.cache import cache
from django.utils.html import escape
from django.utils.text import slugify

from . import glossary_text as own
from .models import Card

# Scryfall's lists, and what we call their words. Later lists win: a word that is both is its main kind.
CATALOGS = {"flavor-words": "name", "ability-words": "word", "keyword-actions": "action", "keyword-abilities": "ability"}
KINDS = {"ability": "Abilities", "action": "Actions", "word": "Ability words", "name": "Card names"}
ONE = {"ability": "Ability", "action": "Action", "word": "Ability word", "name": "Card name"}


def lists_file():
    return settings.DATA_DIR / "scryfall" / "keywords.json"


def save_lists(client):
    """Fetch Scryfall's lists of keywords (four small requests), so new ones show up with the sync."""
    lists = {name: client.catalog(name) for name in CATALOGS}
    if not lists["keyword-abilities"]:
        raise ValueError("Scryfall's keyword list is empty")
    path = lists_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(".part")
    part.write_text(json.dumps(lists, ensure_ascii=False), encoding="utf-8")
    part.replace(path)


def load_lists():
    """{lowercase keyword: (its spelling, kind)}"""
    try:
        lists = json.loads(lists_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):  # not synced yet: the cards alone will do
        return {}
    return {word.lower(): (word, kind) for name, kind in CATALOGS.items() for word in lists.get(name, [])}


def _read_cards():
    """{lowercase keyword: what the cards tell about it}"""
    seen = defaultdict(lambda: {"spelling": Counter(), "count": 0, "dash": 0, "lead": 0, "inside": 0, "texts": {}, "card": None})
    cards = Card.objects.exclude(keywords=[]).order_by("edhrec_rank").values_list("pk", "name", "keywords", "oracle_text", "card_faces")
    for pk, name, keywords, text, faces in cards.iterator():
        lines = "\n".join([text or ""] + [f.get("oracle_text") or "" for f in faces or []]).split("\n")
        for keyword in keywords:
            entry, word = seen[keyword.lower()], re.escape(keyword)
            entry["spelling"][keyword] += 1
            entry["count"] += 1
            entry["card"] = entry["card"] or (str(pk), name)  # the most played one
            for line in lines:
                if keyword.lower() not in line.lower():
                    continue
                if re.match(rf"\W*{word} [—–] ", line, re.I):
                    entry["dash"] += 1
                elif re.match(rf"(?:[^.:()]*, )?{word}\b", line, re.I):
                    entry["lead"] += 1
                else:
                    entry["inside"] += 1
                # The explanation in brackets right behind the word, or else behind its sentence.
                for sure, pattern in ((2, rf"(?:[^.:()]*, )?{word}\b[^(\n,.]*\.? ?\(([^()]+(?:\([^()]*\)[^()]*)*)\)"),
                                      (1, rf".*?\b{word}\w*[^()\n]*\(([^()]+)\)")):
                    if found := re.match(pattern, line, re.I):
                        entry["texts"].setdefault(found[1], [0, sure, str(pk), name])[0] += 1
                        break
    return seen


def _kind(entry):
    """What kind of word it looks like on the cards, for one no list has."""
    if entry["dash"] > max(entry["lead"], entry["inside"]):
        return "name"
    return "ability" if entry["lead"] >= entry["inside"] else "action"


def _build():
    lists, cards, plain = load_lists(), _read_cards(), {k.lower(): (k, *v) for k, v in own.PLAIN.items()}
    entries = {}
    for key in {*lists, *cards, *plain}:
        listed, seen, ours = lists.get(key), cards.get(key), plain.get(key)
        if listed and listed[1] == "name" and not seen and not ours:
            continue  # on a card this app leaves out
        name = listed[0] if listed else ours[0] if ours else seen["spelling"].most_common(1)[0][0]
        kind = listed[1] if listed and listed[1] != "name" else ours[1] if ours else "name" if listed else _kind(seen)
        text, source = (ours[2], None) if ours else ("", None)
        if not text and seen and kind != "name" and seen["texts"]:
            best = max(seen["texts"].items(), key=lambda t: (t[1][1], t[1][0]))
            text, source = best[0], {"pk": best[1][2], "name": best[1][3]}
        entries[key] = {
            "name": name, "slug": slugify(name), "kind": kind, "text": text, "source": source, "count": seen["count"] if seen else 0,
            "spellings": list(seen["spelling"]) if seen else [],
            "card": {"pk": seen["card"][0], "name": seen["card"][1]} if seen else None,
        }
    return dict(sorted(entries.items()))


def entries():
    """{lowercase keyword: entry}, worked out once per sync."""
    from .search import _sync_version

    path = lists_file()
    key = f"glossary-{_sync_version()}-{path.stat().st_mtime_ns if path.exists() else 0}"
    found = cache.get(key)
    if found is None:
        found = _build()
        cache.set(key, found, 60 * 60 * 24)
    return found


def spellings(name):
    """How the cards spell a keyword typed in any case, for a search."""
    entry = entries().get(name.strip().lower())
    return entry["spellings"] if entry and entry["spellings"] else [name.strip()]


def mark(text, keywords, link):
    """Escape a card's text, and pass the first mention of each of its keywords to ``link(entry, words)``.

    Returns (text, [markup]): \\x00n\\x00 in the text stands for markup n, so later steps can't touch what's inside it."""
    known = entries()
    wanted = {k.lower(): known[k.lower()] for k in [*keywords, *own.EVERYWHERE] if k.lower() in known}
    pieces = re.split(r"(\([^()]*\))", text)  # the odd ones are explanations in brackets
    spots, taken = [], []
    for entry in sorted(wanted.values(), key=lambda e: -len(e["name"])):
        if not entry["text"]:
            continue
        word = re.escape(entry["name"])
        for ending in (r"(?!\w)", r"(?:s|es|d|ed)\b"):  # "Equip" before "equipped"
            spot = next(((i, m.start(), m.end()) for i in range(0, len(pieces), 2)
                         for m in re.finditer(rf"(?<!\w){word}{ending}", pieces[i], re.I)
                         if not any(i == j and m.start() < end and start < m.end() for j, start, end in taken)), None)
            if spot:
                taken.append(spot)
                spots.append((*spot, entry))
                break
    markup = []
    for i, start, end, entry in sorted(spots, key=lambda s: s[:2], reverse=True):
        markup.append(link(entry, pieces[i][start:end]))
        pieces[i] = f"{pieces[i][:start]}\x00{len(markup) - 1}\x00{pieces[i][end:]}"
    return escape("".join(pieces)), markup
