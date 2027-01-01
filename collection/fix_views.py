"""Fix gaps (what a deck is short of, and the cards that would fix it) and putting one card in a deck in place of another."""

from django.contrib import messages
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from cards.models import Card

from . import ownership, planner, themes, wishlists
from .deck_views import _get_deck, deck_check, deck_identity, deck_needs, deck_reasons, find_query, grouped_slots
from .mana import fit_lands, mana_check, produces
from .models import DeckSlot, WishItem
from .params import as_uuid, local_next
from .reasons import COLOR_NAMES
from .roles import BY_KEY, is_land

SHOWN_FOR_EACH = 6


def judge(deck):
    """The planner's view of a deck's cards and the ones it could add, for picking one card at a time."""
    return planner.Planner(deck, deck.upgrade_budget, deck.per_card_cap, chosen=themes.find_all(deck.plan_theme)[0]).prepare()


def _gaps(deck, checks, mana):
    """What the deck is short of, the biggest gap first."""
    gaps = []
    for n in deck_needs(checks, mana):
        low = mana["target"] if n["key"] == "lands" else n["low"]
        gaps.append({"key": n["key"], "label": n["label"], "count": n["count"], "aim": n["range"].lstrip("~"), "missing": low - n["count"]})
    if mana["land_status"] != "low":
        for row in mana["colors"]:
            if row["status"] == "low":
                name = COLOR_NAMES[row["color"]]
                gaps.append({"key": f"color-{row['color']}", "color": row["color"], "label": f"{name.capitalize()} mana", "count": row["lands"],
                             "aim": f"{row['need']} lands that make it", "missing": row["need"] - row["lands"]})
    return sorted(gaps, key=lambda g: -g["missing"])


def deck_fix(request, pk):
    deck = _get_deck(request, pk)
    if not (deck.format.has_commander and deck.commanders()):
        return render(request, "decks/fix.html", {"deck": deck, "no_commander": True})
    groups = grouped_slots(deck)
    checks, identity = deck_check(deck, groups), deck_identity(deck)
    mana = mana_check(deck, [s for g in groups.values() for s in g], identity)
    fit_lands(checks, mana)
    gaps = _gaps(deck, checks, mana)
    plan = judge(deck) if gaps else None
    for gap in gaps:
        if color := gap.get("color"):
            fits = lambda c, color=color: is_land(c) and color in produces(c, identity)  # noqa: E731
        elif gap["key"] == "lands":
            fits = lambda c: is_land(c) and bool(produces(c, identity) or not identity)  # noqa: E731
        else:
            fits = lambda c, job=gap["key"]: job in plan.roles.get(c.pk, ())  # noqa: E731
        gap["cards"] = plan.fixes(fits, SHOWN_FOR_EACH)
        if (gap["key"] == "lands" or gap.get("color")) and (basic := plan.basic_for(gap.get("color"))):
            gap["cards"].append(basic)
    found = {c.pk: c for g in gaps for c in g["cards"]}
    if found:
        reasons = deck_reasons(deck, list(found.values()))
        owned, price = ownership.owned_counts(request.user, [str(pk) for pk in found]), wishlists.cheapest(list(found))
    for gap in gaps:
        gap["rows"] = [{
            "card": c, "own": 0 if c.pk in plan.spare else owned.get(str(c.pk), 0), "basic": c.is_basic_land,
            "spare": "you have a spare" if c.pk in plan.spare else "",
            "price": None if c.is_basic_land or deck.on_arena else price.get(c.pk),
            "why": reasons.why(c, (plan.row.get(c.pk) or {}).get("synergy", 0), skip=gap["key"]),
        } for c in gap["cards"]]
    short = {g["key"] for g in gaps}
    return render(request, "decks/fix.html", {
        "deck": deck, "gaps": gaps, "find_query": find_query(deck), "problems": [p for p in checks["check"].problems if p.level == "bad"],
        "fine": [{**j, "label": BY_KEY[j["key"]].label if j["key"] in BY_KEY else j["label"]} for j in checks["jobs"] + checks["answers"]
                 if j["low"] is not None and j["key"] not in short],
    })


def swap_pick(request, pk):
    """What could make room for a card: shown in a pop-up, or as a page of its own."""
    deck = _get_deck(request, pk)
    card = get_object_or_404(Card.objects.select_related("default_printing"), pk=as_uuid(request.GET.get("card", "")))
    context = {"deck": deck, "card": card, "next": local_next(request) or reverse("decks:view", args=[deck.pk])}
    main = list(deck.slots.filter(board=DeckSlot.Board.MAIN).select_related("card", "card__default_printing").order_by("card__name"))
    if not card.is_basic_land and deck.slots.filter(card=card).exclude(board=DeckSlot.Board.SIDEBOARD).exists():
        context["already"] = True
    else:
        owned = ownership.owned_counts(request.user, [str(card.pk)]).get(str(card.pk), 0)
        context |= {"slots": main, "owned": owned}
        if deck.format.has_commander and deck.commanders():
            plan = judge(deck)
            context |= {"cuts": plan.cuts_for(card), "open_slots": plan.open_slots, "legal": plan._legal(card), "bracket": plan.bracket,
                        "in_bracket": plan.within_bracket(card), "why": deck_reasons(deck, [card]).why(card), "spare": card.pk in plan.spare}
        else:
            context |= {"legal": True, "in_bracket": True}
    return render(request, "decks/_swap.html" if request.GET.get("popup") else "decks/swap.html", context)


@require_POST
@transaction.atomic
def swap_make(request, pk):
    """Put a card in the deck, for the one named in ``out`` or beside the others."""
    deck = _get_deck(request, pk)
    card = get_object_or_404(Card, pk=as_uuid(request.POST.get("card", "")))
    out = get_object_or_404(Card, pk=as_uuid(request.POST["out"])) if request.POST.get("out") else None
    back = local_next(request) or reverse("decks:view", args=[deck.pk])
    added, cut = planner.apply(deck, [(out.pk if out else None, card.pk)], label=f"Before adding {card.name}"[:120])
    if not added:
        messages.error(request, f"{out.name} isn't in the deck any more." if out and not deck.slots.filter(card=out).exists() else f"{card.name} is in the deck already.")
        return redirect(back)
    text = f"{card.name} is in the deck" + (f", {out.name} is out." if cut else ".")
    # A card you own doesn't need to be on the deck's wish list any more.
    if ownership.owned_counts(request.user, [str(card.pk)]).get(str(card.pk)) and WishItem.objects.filter(wishlist__deck=deck, card=card).delete()[0]:
        text += " It's off the wish list too."
    messages.success(request, text + " The old list is in History.")
    return redirect(back)
