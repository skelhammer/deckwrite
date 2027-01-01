"""Why a card would suit one deck, or be a better pick than one already in it: what the deck is short of, its themes, its near combos. Rules and synced data only."""

import re
from collections import Counter

from django.conf import settings

from cards.models import CardTag

from . import combos, themes
from .mana import COLORS, mana_check, produces
from .planner import creature_types, deck_themes
from .roles import BY_KEY, SHOWN, card_roles, is_land

MOST = 2  # reasons shown for a card
TYPICAL, SIGNATURE = 15, 40  # % more often in these decks than in others
STAPLE = 100  # the most played cards of the whole format
COLOR_NAMES = dict(zip("WUBRGC", ("white", "blue", "black", "red", "green", "colorless")))
# Tags shared by a deck's cards that say nothing a player would call a reason.
DULL = {"commander", "noncreature", "slith ability", "nonbasic basic land type", "plains", "island", "swamp", "mountain", "forest"}

# Tags whose own names read oddly.
SAY = {"cast trigger you": "Rewards casting spells", "removal sacrifice": "Makes players sacrifice", "mill opponent": "Mills opponents", "mill any": "Mills"}


def _say(tag):
    if tag.endswith(" matters"):
        return f"Cares about {tag.removesuffix(' matters')}"
    return SAY.get(tag, tag.capitalize())


def _and(words):
    words = list(words)
    return " and ".join([", ".join(words[:-1]), words[-1]] if len(words) > 1 else words)


def _aim(job):
    return f"{job['low']}–{job['high']}" if job["high"] else f"{job['low']} or more"


def _text(card):
    return " ".join([card.oracle_text or "", *(f.get("oracle_text") or "" for f in card.card_faces or [])])


class Reasons:
    def __init__(self, deck, slots, checks, identity, cards):
        """``checks`` are the deck's job counts and bracket (deck_views.deck_check); ``cards`` the ones to explain."""
        self.identity = identity
        mine = [s.card for s in slots if s.board == "main"]
        spells = [c for c in mine if not is_land(c)]
        self.jobs = {j["key"]: j for j in checks["jobs"]}
        self.roles = card_roles(cards)
        self.mana = mana_check(deck, slots, identity)
        commander = deck.format.legality_key == "commander"
        self.bracket = (deck.target_bracket or (checks["check"].bracket or {}).get("low", 2)) if commander else None
        most = settings.COMMANDER_BRACKET_GAME_CHANGERS.get(self.bracket) if commander else None
        self.no_changers = most is not None and sum(s.card.is_game_changer for s in slots if s.board != "sideboard") >= most
        # The creature types the deck is built on: picked in its settings, else the ones most of its creatures share.
        found = deck_themes(spells) if spells else []
        picked = [t.tribe for t in themes.find_all(deck.plan_theme)[0] if t.tribe]
        counts = Counter(t for c in spells for t in creature_types(c))
        self.tribes = {t: counts[t] for t in picked or [t.tribe for t in found if t.tribe]}
        self.words = {t: re.compile(rf"\b({re.escape(t)}|{re.escape(themes.plural(t))})\b") for t in self.tribes}
        tags = {t.tag: t.name for t in found if t.tag and t.name not in DULL}
        per_tag = Counter(CardTag.objects.filter(card__in=[c.pk for c in spells], tag__in=tags).values_list("tag_id", flat=True))
        self.shared = {}
        for card_id, tag in CardTag.objects.filter(card__in=[c.pk for c in cards], tag__in=tags).values_list("card_id", "tag_id"):
            self.shared.setdefault(card_id, []).append((per_tag[tag], tags[tag]))
        two_card = self.bracket is None or self.bracket > settings.COMMANDER_BRACKET_NO_TWO_CARD_COMBOS
        have, close = combos.find(deck, slots)
        self.pieces = {c.pk for f in have if f.certain for c in f.cards}
        close = [f for f in close if f.certain and (two_card or not f.combo.two_card)]
        self.near = {card.pk: group[0] for card, group in combos.by_missing(close).items()}

    def _ties(self, card):
        """What a card shares with the rest of the deck: its creature types and its main theme."""
        ties = []
        for tribe, n in self.tribes.items():
            if tribe in creature_types(card):
                ties.append(f"{tribe}, like {n} of your cards" if n else tribe)
            elif self.words[tribe].search(_text(card)):
                ties.append(f"Works with your {themes.plural(tribe)}")
        if shared := self.shared.get(card.pk):
            n, name = max(shared)
            ties.append(f"{_say(name)}, like {n} of your cards")
        return ties

    def _short(self, jobs):
        return [f"{BY_KEY[j['key']].label}: you have {j['count']}, aim for {_aim(j)}" for j in jobs if j["status"] == "is-low"]

    def why_swap(self, new, old):
        """(what the deck gains, what it loses) when ``new``, which does every job of ``old``, takes its place."""
        mine, theirs = self.roles.get(new.pk, set()), self.roles.get(old.pk, set())
        less = int(old.mana_value - new.mana_value)
        same = _and(BY_KEY[k].label.lower() for k in SHOWN if k in theirs)
        gain = [f"Same job ({same}) for {f'{less} less' if less else 'the same'} mana"]
        if f := self.near.get(new.pk):
            if old not in f.others:
                gain.append(f"Finishes a combo with {_and(c.name for c in f.others)}")
        if extra := [k for k in SHOWN if k in mine - theirs]:
            gain.append(f"Also does {_and(BY_KEY[k].label.lower() for k in extra)}")
        ties, had = self._ties(new), self._ties(old)
        gain += [t for t in ties if t not in had]
        gain.append("Far more Commander decks play it")
        lose = [t for t in had if t not in ties]
        if old.pk in self.pieces:
            lose.insert(0, f"{old.name} is part of a combo in this deck")
        if new.is_game_changer and self.no_changers and not old.is_game_changer:
            lose.insert(0, f"One Game Changer too many for bracket {self.bracket}")
        return gain, lose

    def why(self, card, synergy=0, skip=""):
        """Up to two reasons for a card, the most telling first. ``skip`` is a job the page already names."""
        why, roles, land = [], self.roles.get(card.pk, set()), is_land(card)
        if card.is_game_changer and self.no_changers:
            why.append(f"Careful: one Game Changer too many for bracket {self.bracket}")
        if f := self.near.get(card.pk):
            why.append(f"Finishes a combo with {_and(c.name for c in f.others)}")
        jobs = [self.jobs[k] for k in SHOWN if k in roles and k in self.jobs and k != skip]
        why += self._short(jobs)
        if land and self.mana["land_status"] == "low" and skip != "lands":
            why.append(f"Lands: you have {self.mana['lands']}, aim for about {self.mana['target']}")
        if land and (colors := produces(card, self.identity)):
            every = len(self.identity) > 1 and colors >= set(self.identity)
            why.append("Makes all of your colors" if every else f"Makes {_and(COLOR_NAMES[c] for c in COLORS if c in colors)} mana")
        if "any-tutor" in roles:
            why.append("Finds any card in your deck")
        why += self._ties(card)
        for j in jobs:
            if j["status"] != "is-low":
                label = BY_KEY[j["key"]].label
                why.append(f"{label}, but you already have {j['count']}" if j["status"] == "is-high" else f"{label}: you have {j['count']}")
        if synergy >= TYPICAL:
            why.append(f"{'A signature card of' if synergy >= SIGNATURE else 'More common in'} these decks (+{synergy}%)")
        if card.edhrec_rank and card.edhrec_rank <= STAPLE:
            why.append(f"Number {card.edhrec_rank} of all Commander cards")
        return why[:MOST] or ["Fills this gap" if skip else "Popular, but it fills no gap we can see in your deck"]
