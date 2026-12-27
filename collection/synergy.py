"""How well a commander deck's cards work together, S to F. The grade (grade.py) says whether the deck is built
soundly; this says whether its cards pull the same way.

Three things count: how many cards other players run with this commander (EDHREC, from the copy saved on this
computer), how many share the deck's themes, and how many can end a game. Until the EDHREC pages it needs are saved
there is no score: the other parts alone would grade the same deck differently on another computer. ``look_up`` saves
them; the deck page asks for that after it has opened, so opening a deck never waits for the network.
"""

import json

from cards.models import CardTag

from . import ai, combos, edhrec, themes
from .grade import letter_for
from .models import DeckSlot
from .planner import TYPICAL, creature_types, deck_themes
from .roles import is_land, tags_under

WEIGHTS = {"commander": 45, "theme": 40, "wins": 15}
PLAYED = 10  # a card counts when at least this % of the commander's decks run it
COMMANDER_SHARE = 0.6  # full points when this much of the deck is such cards
THEME_CARDS = 25  # deck-building guides leave 25 to 30 cards for the deck's own plan
WIN_CARDS = 7  # EDHREC's guide asks for at least seven cards that can win
BIG = 6  # a creature with this much power is a way to win
WIN_TAGS = ("alternate-win-condition", "overrun", "extra-combat-phase", "damage-multiplier", "drain-life", "burn-player-each",
            "poison-opponents", "mill-each", "mill-opponent")


def _saved(page):
    path = edhrec._path(page)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return None if data.get("no_page") else ai.rows_by_name(data)


def look_up(deck):
    """Save the EDHREC pages the score needs. The commander's goes first: it also says which themes there are."""
    try:
        edhrec.fetch([c.name for c in deck.commanders()])
        for theme in themes.find_all(deck.plan_theme)[0]:
            edhrec.fetch_tag(theme.slug)
    except edhrec.LookupFailed:
        pass  # offline, or no such page: the score stays open


def _front(card):
    return card.name.split(" // ")[0].lower()


def _on_theme(deck, cards):
    """({card id} that fit the deck's themes, the themes' names). Themes picked in the deck's settings win over guesses."""
    chosen = themes.find_all(deck.plan_theme)[0]
    fits, names = set(), []
    if chosen:
        for theme in chosen:
            names.append(theme.name)
            rows = _saved(f"tags/{theme.slug}") or {}
            typical = {name for name, r in rows.items() if r["synergy"] >= TYPICAL}
            fits |= {c.pk for c in cards if _front(c) in typical
                     or (theme.tribe and (theme.tribe in creature_types(c) or theme.tribe in (c.oracle_text or "")))}
        return fits, names
    found = deck_themes(cards) if cards else []
    tags = [t.tag for t in found if t.tag]
    fits |= set(CardTag.objects.filter(card__in=[c.pk for c in cards], tag__in=tags).values_list("card_id", flat=True))
    for t in found:
        names.append(t.name)
        if t.tribe:
            fits |= {c.pk for c in cards if t.tribe in creature_types(c) or t.tribe in (c.oracle_text or "")}
    return fits, names


def _winners(deck, slots, cards):
    tagged = set(CardTag.objects.filter(card__in=[c.pk for c in cards], tag__in=tags_under(WIN_TAGS)).values_list("card_id", flat=True))
    big = {c.pk for c in cards if "Creature" in c.type_line and str(c.power or "").isdigit() and int(c.power) >= BIG}
    pieces = {c.pk for f in combos.find(deck, slots, near=False)[0] if f.certain for c in f.cards}
    return tagged | big | (pieces & {c.pk for c in cards})


def synergy(deck, slots):
    if not (deck.format.has_commander and deck.format.deck_size >= 100):
        return None
    commanders = [s.card for s in slots if s.board == DeckSlot.Board.COMMANDER]
    cards = [s.card for s in slots if s.board == DeckSlot.Board.MAIN and not is_land(s.card)]
    if not commanders or not cards:
        return None
    parts = []

    def add(key, label, fraction, note):
        parts.append({"key": key, "label": label, "points": round(WEIGHTS[key] * min(1.0, fraction), 1), "max": WEIGHTS[key], "note": note,
                      "status": "ok" if fraction >= 0.95 else "low" if fraction < 0.6 else "close"})

    rows = _saved(edhrec.slug([c.name for c in commanders]))
    if rows:
        n = sum(1 for c in cards if ((rows.get(_front(c)) or {}).get("share") or 0) >= PLAYED)
        add("commander", "Suits the commander", n / len(cards) / COMMANDER_SHARE, f"{n} of {len(cards)} cards are ones its decks often run")
    fits, names = _on_theme(deck, cards)
    add("theme", "On theme", len(fits) / THEME_CARDS, f"{len(fits)} cards, aim for {THEME_CARDS}+: {', '.join(names[:3])}" if names else "no clear theme found")
    wins = len(_winners(deck, slots, cards))
    add("wins", "Ways to win", wins / WIN_CARDS, f"{wins} cards that can end a game, aim for {WIN_CARDS}+")
    # A theme EDHREC has no page for is saved as such, so it counts as looked up.
    complete = bool(rows) and all(edhrec._path(f"tags/{t.slug}").exists() for t in themes.find_all(deck.plan_theme)[0])
    score = round(sum(p["points"] for p in parts)) if complete else None
    return {"score": score, "letter": letter_for(score) if complete else "", "parts": parts, "complete": complete}
