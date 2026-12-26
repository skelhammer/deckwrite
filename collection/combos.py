"""Combos in a deck, and the ones it is a single card away from (Commander Spellbook's data, matched locally)."""

from collections import OrderedDict
from dataclasses import dataclass

from django.db.models import Count, F

from cards.models import Card, Combo, ComboCard

from .models import DeckSlot


@dataclass
class Found:
    combo: Combo
    cards: list
    missing: Card | None = None  # the one card the deck lacks

    @property
    def certain(self):
        """False when it also needs a kind of card, which the deck may or may not have."""
        return not self.combo.needs

    @property
    def others(self):
        return [c for c in self.cards if c != self.missing]


def find(deck, slots, near=True, limit=None):
    """(combos whose named cards the deck has, combos one named card away), most played first.

    A combo can also need "any card that..." (``combo.needs``), which isn't checked: see ``Found.certain``.
    ``limit`` caps the second list, certain and uncertain ones each on their own.
    """
    played = [s for s in slots if s.board in (DeckSlot.Board.MAIN, DeckSlot.Board.COMMANDER)]
    in_deck = {s.card_id for s in played}
    commanders = {s.card_id for s in played if s.board == DeckSlot.Board.COMMANDER}
    if not in_deck:
        return [], []
    held = (
        ComboCard.objects.filter(card__in=in_deck).values("combo").annotate(n=Count("pk"))
        .filter(n__gte=F("combo__size") - (1 if near else 0)).values_list("combo", flat=True)
    )
    combos = Combo.objects.filter(pk__in=held).order_by("-popularity", "id")
    if deck.format.uses_color_identity and commanders:
        identity = set().union(*(s.card.color_identity for s in played if s.card_id in commanders))
        combos = combos.filter(identity__contained_by=sorted(identity))
    combos = list(combos.defer("description", "prerequisites"))
    links = {}
    for link in ComboCard.objects.filter(combo__in=[c.pk for c in combos]):
        links.setdefault(link.combo_id, []).append(link)
    key, legal = deck.format.legality_key, {}
    cards = Card.objects.select_related("default_printing").in_bulk({x.card_id for group in links.values() for x in group})
    have, close, count = [], [], {True: 0, False: 0}
    for combo in combos:
        uses = links.get(combo.pk, [])
        missing = [x for x in uses if x.card_id not in in_deck]
        # A combo that starts from the command zone needs its card to be this deck's commander.
        if any(x.must_be_commander and x.card_id not in commanders for x in uses):
            continue
        found = Found(combo, sorted((cards[x.card_id] for x in uses), key=lambda c: c.name))
        if not missing:
            have.append(found)
        elif len(missing) == 1 and (limit is None or count[found.certain] < limit):
            card = cards[missing[0].card_id]
            if card.pk not in legal:
                legal[card.pk] = (card.legality(key) in ("legal", "restricted")
                                  and (not deck.on_arena or bool(card.arena_rarity)))
            if legal[card.pk]:
                found.missing = card
                close.append(found)
                count[found.certain] += 1
    return have, close


def by_missing(close):
    """OrderedDict of missing card -> its combos, the cards with the most-played combos first."""
    groups = OrderedDict()
    for f in close:
        groups.setdefault(f.missing, []).append(f)
    return groups
