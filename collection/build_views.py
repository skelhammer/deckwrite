"""Building a new deck around a commander: pick one, choose a direction, look the list over, create it.

Nothing is saved until the deck is created. Every choice is in the page's address, so Back undoes the last one."""

from collections import Counter

from django import forms
from django.contrib import messages
from django.db import transaction
from django.db.models import Q
from django.shortcuts import redirect, render
from django.urls import reverse

from cards.models import Card

from . import ownership, planner, rules, themes, wishlists
from .forms import ThemeForm
from .importing import default_format
from .models import Deck, DeckSlot
from .params import MAX_COPIES, as_int, as_uuid
from .plan_views import _job_row, _summary
from .roles import BY_KEY, SHOWN, is_land

FOUND_LIMIT = 30
MAX_SKIPPED = 100
START = {"target_bracket": "2", "upgrade_budget": str(planner.DEFAULT_BUDGET)}
PARTNERED = Q(oracle_text__icontains="partner") | Q(oracle_text__icontains="friends forever") | Q(oracle_text__icontains="doctor's companion")
PARTNERED |= Q(type_line__contains="Background") | Q(type_line__contains="Time Lord Doctor") | Q(oracle_text__icontains="choose a background")


class BuildForm(ThemeForm):
    class Meta:
        model = Deck
        fields = ["upgrade_budget", "per_card_cap", "target_bracket"]
        widgets = {
            "upgrade_budget": forms.NumberInput(attrs={"min": 0, "step": "0.01", "placeholder": planner.DEFAULT_BUDGET}),
            "per_card_cap": forms.NumberInput(attrs={"min": 0, "step": "0.01", "placeholder": "any"}),
            "target_bracket": forms.Select(choices=[(n, f"{n}: {name}") for n, name, _ in rules.BRACKETS]),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["theme"].widget.attrs["placeholder"] = "What its decks usually do"

    def clean(self):
        data = super().clean()
        for name in ("upgrade_budget", "per_card_cap"):
            if data.get(name) is not None and data[name] < 0:
                self.add_error(name, "Use 0 or more.")
        return data


def _leads(card, form):
    return card.can_be_commander and card.legality(form.legality_key) == "legal"


def _free(owner, ids):
    """The ids of these cards with a copy that no deck uses."""
    ids = [str(i) for i in ids]
    used = ownership.usage(owner, ids)
    return {cid for cid, n in ownership.owned_counts(owner, ids).items() if n > (used[cid].used if cid in used else 0)}


def _commanders(data, form):
    """The commander asked for and its partner, when the two can lead a deck together."""
    card = Card.objects.select_related("default_printing").filter(pk=as_uuid(data.get("commander"))).first()
    if not card or not _leads(card, form):
        return []
    partner = Card.objects.select_related("default_printing").filter(pk=as_uuid(data.get("partner"))).first()
    return [card, partner] if partner and partner.legality(form.legality_key) == "legal" and rules.partner_options(card, [partner]) else [card]


def _pick(request, form):
    """The first step: the legends the player owns, or any other by name."""
    owned = ownership.owned_counts(request.user)
    used = ownership.usage(request.user, list(owned))
    mine = list(Card.objects.filter(pk__in=list(owned)).select_related("default_printing"))
    spare = [set(c.color_identity) for c in mine if owned[str(c.pk)] > (used[str(c.pk)].used if str(c.pk) in used else 0) and not is_land(c)
             and c.legality(form.legality_key) in ("legal", "restricted")]

    def rows(cards, price=None):
        return [{"card": c, "fits": sum(x <= set(c.color_identity) for x in spare), "owned": str(c.pk) in owned, "price": (price or {}).get(c.pk),
                 "in": [name for _, name, _ in used[str(c.pk)].decks] if str(c.pk) in used else []} for c in cards]

    legends = rows(c for c in mine if _leads(c, form))
    legends.sort(key=lambda r: (bool(r["in"]), -r["fits"], r["card"].edhrec_rank or 10**6))
    q = request.GET.get("q", "").strip()[:100]
    found = []
    if q:
        names = Card.objects.filter(name__icontains=q).select_related("default_printing").order_by("edhrec_rank", "name")
        names = names.filter(Q(type_line__contains="Legendary") | Q(oracle_text__icontains="can be your commander"))
        found = [c for c in names[:200] if _leads(c, form)][:FOUND_LIMIT]
        found = rows(found, wishlists.cheapest([c.pk for c in found]))
    return render(request, "decks/build_pick.html", {"legends": legends, "q": q, "found": found, "spare": len(spare)})


def _groups(plan, slots):
    """The cards under what they do for the deck. One with two jobs stands under the first."""
    why = {s.add.pk: s for s in plan.swaps if s.add}
    groups = {"lands": ("Lands", []), **{k: (BY_KEY[k].label, []) for k in SHOWN}, "creatures": ("Other creatures", []), "rest": ("Everything else", [])}
    for slot in slots:
        card, swap = slot.card, why.get(slot.card_id)
        jobs = plan.roles.get(card.pk, ())
        kind = "creatures" if "Creature" in card.type_line.split(" // ")[0] else "rest"
        key = "lands" if is_land(card) else next((k for k in SHOWN if k in jobs), kind)
        basic = card.is_basic_land
        groups[key][1].append({
            "card": card, "qty": slot.quantity, "basic": basic, "price": swap.price if swap and swap.buy else None,
            "in": swap.owned if swap and swap.buy else "", "why": "" if basic or not swap else "; ".join(swap.why_add),
        })
    for _, items in groups.values():
        items.sort(key=lambda i: (i["basic"], i["card"].mana_value, i["card"].name))
    return [{"key": k, "label": label, "items": items, "count": sum(i["qty"] for i in items)} for k, (label, items) in groups.items() if items]


def deck_build(request):
    form = default_format()
    if request.method == "POST":
        return _create(request, form)
    leaders = _commanders(request.GET, form)
    if not leaders:
        if request.GET.get("commander"):
            messages.error(request, "That card can't lead a Commander deck. Pick another.")
        return _pick(request, form)

    data = request.GET.copy()
    for name, value in START.items():
        data.setdefault(name, value)
    skipped = list(dict.fromkeys(str(pk) for pk in map(as_uuid, data.getlist("skip")) if pk))[-MAX_SKIPPED:]
    deck = Deck(owner=request.user, format=form)
    choices = BuildForm(data, instance=deck)
    if choices.is_valid():
        deck.plan_theme = choices.cleaned_data["theme"]
    else:
        deck = Deck(owner=request.user, format=form, target_bracket=int(START["target_bracket"]))
    deck.plan_skip = skipped

    free = _free(request.user, [c.pk for c in leaders])
    cost = wishlists.cheapest([c.pk for c in leaders if str(c.pk) not in free])
    budget = planner.DEFAULT_BUDGET if deck.upgrade_budget is None else deck.upgrade_budget
    board = DeckSlot.Board.COMMANDER
    plan = planner.Planner(deck, max(0, budget - sum(cost.values())), deck.per_card_cap, chosen=themes.find_all(deck.plan_theme)[0],
                           slots=[DeckSlot(deck=deck, card=c, board=board, quantity=1) for c in leaders]).run()
    slots = plan.even_basics(plan.slots_after())
    after = _summary(deck, slots, plan.identity)
    main = [s for s in slots if s.board == DeckSlot.Board.MAIN]
    buys = [s for s in plan.swaps if s.buy]

    partners = rules.partner_options(leaders[0], Card.objects.filter(PARTNERED).order_by("name")) if Card.objects.filter(PARTNERED, pk=leaders[0].pk).exists() else []
    partners = [c for c in partners if c.legality(form.legality_key) == "legal"]
    have = ownership.owned_counts(request.user, [str(c.pk) for c in partners])
    cards = Card.objects.in_bulk([as_uuid(s) for s in skipped])

    def without(pk):
        rest = data.copy()
        rest.setlist("skip", [s for s in skipped if s != pk])
        return f"{reverse('decks:build')}?{rest.urlencode()}"

    return render(request, "decks/build.html", {
        "leaders": [{"card": c, "owned": str(c.pk) in free, "price": cost.get(c.pk)} for c in leaders], "deck": None, "draft": deck, "plan": plan, "form": choices,
        "groups": _groups(plan, main), "main": main, "mana": after["mana"], "grade": after["grade"],
        "jobs": [_job_row(j, j) for j in after["jobs"]],
        "total": sum(s.quantity for s in slots), "buy_count": len(buys) + len(leaders) - len(free), "spent": plan.spent + sum(cost.values()),
        "open": max(0, form.deck_size - sum(s.quantity for s in slots)),
        "partners": [{"card": c, "on": c in leaders[1:], "owned": str(c.pk) in have} for c in sorted(partners, key=lambda c: (str(c.pk) not in have, c.name))],
        "theme_ideas": themes.for_commander([c.name for c in leaders])[:14], "theme_names": themes.all_names(),
        "name": request.GET.get("name") or _free_name(request.user, leaders[0]),
        "skipped": [{"card": cards[as_uuid(s)], "undo": without(s)} for s in skipped if as_uuid(s) in cards],
    })


def _free_name(owner, card, wanted=""):
    """A name no other deck of the player has."""
    base = name = (wanted.strip() or card.name.split(" // ")[0].split(",")[0])[:190]
    n = 2
    while Deck.objects.filter(owner=owner, name__iexact=name).exists():
        name, n = f"{base} {n}", n + 1
    return name


@transaction.atomic
def _create(request, form):
    """Save the deck as it was shown: cards with a free copy go in, the ones to buy go on its wish list."""
    leaders = _commanders(request.POST, form)
    if not leaders:
        messages.error(request, "Pick a commander first.")
        return redirect("decks:build")
    wanted = Counter()
    for value in request.POST.getlist("card")[:form.deck_size]:
        pk, _, n = value.partition(":")
        if as_uuid(pk):
            wanted[as_uuid(pk)] = max(1, min(MAX_COPIES, as_int(n, 1)))
    deck = Deck(owner=request.user, format=form)
    choices = BuildForm(request.POST, instance=deck)
    if choices.is_valid():
        deck.plan_theme = choices.cleaned_data["theme"]
    else:
        deck = Deck(owner=request.user, format=form)
    deck.name = _free_name(request.user, leaders[0], request.POST.get("name", ""))
    deck.plan_skip = [str(pk) for pk in map(as_uuid, request.POST.getlist("skip")[:MAX_SKIPPED]) if pk]
    deck.save()
    lead = {c.pk for c in leaders}
    cards = [c for pk, c in Card.objects.in_bulk(list(wanted)).items() if pk not in lead]
    free = _free(request.user, [c.pk for c in [*leaders, *cards]])
    to_buy = [c for c in [*leaders, *cards] if not c.is_basic_land and str(c.pk) not in free]
    everything = bool(request.POST.get("everything"))
    DeckSlot.objects.bulk_create(
        [DeckSlot(deck=deck, card=c, board=DeckSlot.Board.COMMANDER, quantity=1) for c in leaders]
        + [DeckSlot(deck=deck, card=c, board=DeckSlot.Board.MAIN, quantity=wanted[c.pk] if c.is_basic_land else 1)
           for c in cards if everything or c not in to_buy])
    if to_buy:
        wishlist = wishlists.deck_list(deck)
        for card in to_buy:
            wishlists.add(wishlist, card)
    count = sum(s.quantity for s in deck.slots.all())
    messages.success(request, f"Created {deck.name} with {count} cards." + (f" The {len(to_buy)} to buy {'is' if len(to_buy) == 1 else 'are'} on its wish list." if to_buy else ""))
    return redirect("decks:view", pk=deck.pk)


