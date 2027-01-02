"""The Upgrade, Plan and combo pages of a deck."""

from django.conf import settings
from django import forms
from django.contrib import messages
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from cards.models import Card, Combo

from . import combos, ownership, planner, themes, wants, wishlists
from .deck_views import _get_deck, annotate_slot, deck_check, deck_identity, deck_reasons, find_query
from .forms import ThemeForm
from .grade import grade
from .synergy import synergy
from .mana import fit_lands, mana_check
from .models import Deck
from .params import as_uuid, local_next
from .roles import BY_KEY, is_land
from .swap_views import find_gaps, gap_cards
from .upgrades import better_options

NEAR_LIMIT = 60


def _tags(placeholder):
    return forms.CharField(required=False, max_length=300, widget=forms.TextInput(attrs={
        "list": "tag-names", "placeholder": placeholder, "autocomplete": "off", "data-tokens": wants.MOST}))


class PlanForm(ThemeForm):
    OPTIONS = ("colors", "want", "avoid", "most_swaps", "top_cost")  # kept in Deck.plan_options

    colors = forms.MultipleChoiceField(required=False, choices=[(k, v.capitalize()) for k, v in planner.COLOR_NAMES.items()])
    want = _tags("e.g. tokens, lifegain")
    avoid = _tags("e.g. tutors, extra turns")
    most_swaps = forms.IntegerField(required=False, min_value=1, max_value=99, label="Most swaps", widget=forms.NumberInput(attrs={"placeholder": "any"}))
    top_cost = forms.IntegerField(required=False, min_value=0, max_value=20, label="Highest mana value", widget=forms.NumberInput(attrs={"placeholder": "any"}))
    commander = forms.CharField(required=False, max_length=200, widget=forms.TextInput(attrs={"list": "commander-names", "placeholder": "the deck's own", "autocomplete": "off"}))

    class Meta:
        model = Deck
        fields = ["upgrade_budget", "per_card_cap", "target_bracket"]
        labels = {"upgrade_budget": "Budget ($)", "per_card_cap": "Most for one card ($)", "target_bracket": "Bracket"}
        widgets = {
            "upgrade_budget": forms.NumberInput(attrs={"min": 0, "step": "0.01", "placeholder": planner.DEFAULT_BUDGET}),
            "per_card_cap": forms.NumberInput(attrs={"min": 0, "step": "0.01", "placeholder": "any"}),
            "target_bracket": forms.Select(choices=[("", "Not set"), *((n, n) for n in range(1, 6))]),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["commander"].initial = self.instance.plan_commander.name if self.instance.plan_commander else ""
        for name in self.OPTIONS:
            value = self.instance.plan_options.get(name)
            self.fields[name].initial = ", ".join(value) if value and name in ("want", "avoid") else value

    def _clean_tags(self, name):
        found, unknown = wants.find_all(self.cleaned_data[name])
        if unknown:
            raise forms.ValidationError(f"No tag called “{unknown[0]}”. Pick one from the list.")
        return found[:wants.MOST]

    def clean_want(self):
        return self._clean_tags("want")

    def clean_avoid(self):
        return self._clean_tags("avoid")

    def clean_commander(self):
        name = self.cleaned_data["commander"].strip()
        if not name:
            return None
        found = Card.objects.filter(Q(name__iexact=name) | Q(name__istartswith=f"{name} // ")).first()
        if not found:
            matches = [c for c in Card.objects.filter(name__istartswith=name)[:50] if c.can_be_commander]
            found = matches[0] if len(matches) == 1 else None
        if not found:
            raise forms.ValidationError(f"No card called “{name}”.")
        if not found.can_be_commander or found.legality(self.instance.format.legality_key) != "legal":
            raise forms.ValidationError(f"{found.name} can't be the commander of this deck.")
        return None if found in self.instance.commanders() else found

    def save(self, commit=True):
        self.instance.plan_commander = self.cleaned_data["commander"]
        self.instance.plan_options = {k: self.cleaned_data[k] for k in self.OPTIONS if self.cleaned_data[k] not in (None, "", [])}
        return super().save(commit)

    def clean(self):
        data = super().clean()
        for name in ("upgrade_budget", "per_card_cap"):
            if data.get(name) is not None and data[name] < 0:
                self.add_error(name, "Use 0 or more.")
        return data


def _summary(deck, slots, identity=None):
    for s in slots:
        annotate_slot(s)
    checks = deck_check(deck, {"all": slots})
    mana = mana_check(deck, slots, deck_identity(deck) if identity is None else identity)
    fit_lands(checks, mana)
    return {"jobs": checks["jobs"], "mana": mana, "checks": checks,
            "grade": grade(deck, checks["check"], checks["jobs"], checks["answers"], mana), "synergy": synergy(deck, slots)}


def _job_row(before, after):
    """One line of the before and after table: the counts, what to aim for, and how the plan leaves it."""
    low, high, n = after["low"], after["high"], after["count"]
    if low is None:
        aim, verdict, css = "", "", ""
    else:
        aim = f"{low}–{high}" if high else f"{low}+"
        verdict, css = (f"{low - n} short", "warn") if n < low else (f"{n - high} over", "warn") if high and n > high else ("On target", "ok")
    return {"label": after["label"], "now": before["count"], "then": n, "aim": aim, "verdict": verdict, "css": css, "why": after.get("why", "")}


def _count(summary, gap):
    """How many the deck has of what a gap is about."""
    if color := gap.get("color"):
        return next((r["lands"] for r in summary["mana"]["colors"] if r["color"] == color), 0)
    if gap["key"] == "lands":
        return summary["mana"]["lands"]
    return next((j["count"] for j in [*summary["jobs"], *summary["checks"]["answers"]] if j["key"] == gap["key"]), 0)


def deck_upgrades(request, pk):
    """The Upgrade page: what the deck is short of, and the swaps with spare cards that help most. With ?gap= the
    cards for one gap, those to buy too. Decks without a commander get the simpler list of better options."""
    deck = _get_deck(request, pk)
    if not deck.format.has_commander:
        return _better_options(request, deck)
    if not deck.commanders():
        return render(request, "decks/upgrade.html", {"deck": deck, "no_commander": True})
    chosen = themes.find_all(deck.plan_theme)[0]
    wanted = request.GET.get("gap")
    plan = planner.Planner(deck, deck.upgrade_budget if wanted else 0, deck.per_card_cap, chosen=chosen, owned_only=not wanted)
    before = _summary(deck, plan.real_slots)
    gaps = find_gaps(deck, before["checks"], before["mana"])
    short = {g["key"] for g in gaps}
    context = {
        "deck": deck, "plan": plan, "gaps": gaps,
        "problems": [p for p in before["checks"]["check"].problems if p.level == "bad"],
        "fine": [BY_KEY[j["key"]].label if j["key"] in BY_KEY else j["label"] for j in before["jobs"] + before["checks"]["answers"]
                 if j["low"] is not None and j["key"] not in short],
    }
    if wanted:
        gap = next((g for g in gaps if g["key"] == wanted), None)
        if not gap:  # fixed since, by the last swap
            return redirect("decks:upgrades", pk=deck.pk)
        plan.prepare()
        return render(request, "decks/upgrade.html", context | {"gap": gap, "rows": gap_cards(deck, plan, gap), "find_query": find_query(deck)})
    plan.run()
    after = _summary(deck, plan.slots_after(), plan.identity)
    for g in gaps:
        g["then"] = _count(after, g)
        # Cheaper spells need fewer lands, so the finished deck's own target counts.
        g["enough"] = g["key"] == "lands" and after["mana"]["land_status"] != "low" and g["then"] < before["mana"]["target"] - 1
    return render(request, "decks/upgrade.html", context | _plan_context(deck, plan, before, after, gaps))


def _plan_context(deck, plan, before, after, gaps):
    """What the list of swaps shows, on the Upgrade and Plan pages."""
    kept = Card.objects.in_bulk([as_uuid(c) for c in deck.plan_keep + deck.plan_skip])
    return {
        "after": after, "before": before, "swaps": plan.by_need([(g["key"], g["label"]) for g in gaps]),
        "jobs": [_job_row(b, a) for b, a in zip(before["jobs"], after["jobs"])],
        "scores": [(name, b, a) for name, b, a in (("Grade", before["grade"], after["grade"]), ("Synergy", before["synergy"], after["synergy"]))
                   if b and a and (name == "Grade" or b["complete"] and a["complete"])],
        "buys": [s for s in [plan.commander_swap, *plan.swaps] if s and s.buy],
        "must_go": {s.cut.pk for s in plan.swaps if s.cut and not plan._legal(s.cut)},
        "open": max(0, deck.format.deck_size - sum(s.quantity for s in plan.slots_after() if s.board != "sideboard")),
        "keep": [kept[as_uuid(c)] for c in deck.plan_keep if as_uuid(c) in kept],
        "skip": [kept[as_uuid(c)] for c in deck.plan_skip if as_uuid(c) in kept],
    }


def deck_plan(request, pk):
    """The Plan page: build toward a budget, themes, a bracket or another commander, with cards to buy."""
    deck = _get_deck(request, pk)
    if not (deck.format.has_commander and deck.commanders()):
        return render(request, "decks/plan.html", {"deck": deck, "no_commander": True})
    if request.method == "POST":
        if "reset" in request.POST:
            deck.plan_options, deck.plan_commander = {}, None
            deck.save(update_fields=["plan_options", "plan_commander"])
            return redirect("decks:plan", pk=deck.pk)
        form = PlanForm(request.POST, instance=deck)
        if form.is_valid():
            form.save()
        else:
            messages.error(request, " ".join(e if f in ("theme", "commander", "want", "avoid", "colors") else
                                             f"{form.fields[f].label}: {e}" if f in ("most_swaps", "top_cost") else "Budget and price must be 0 or more, up to 999999.99."
                                             for f, errors in form.errors.items() for e in errors))
        return redirect("decks:plan", pk=deck.pk)
    popular = request.GET.get("style") == "popular"
    plan = planner.Planner(deck, deck.upgrade_budget, deck.per_card_cap, own_theme=not popular,
                           chosen=themes.find_all(deck.plan_theme)[0], commander=deck.plan_commander, tune=deck.plan_options).run()
    colors = deck.plan_options.get("colors", [])
    before, after = _summary(deck, plan.real_slots), _summary(deck, plan.slots_after(), plan.identity)
    gaps = find_gaps(deck, before["checks"], before["mana"])
    ideas = planner.commander_ideas(deck, plan.chosen, [s.card for s in plan.real_slots if s.board == "main" and not is_land(s.card)], colors) if plan.chosen or colors else []
    return render(request, "decks/plan.html", _plan_context(deck, plan, before, after, gaps) | {
        "deck": deck, "plan": plan, "buy": True, "popular_style": popular, "form": PlanForm(instance=deck), "ideas": ideas,
        "theme_ideas": themes.for_commander([c.name for c in plan.commanders])[:12], "theme_names": themes.all_names(),
        "tag_names": wants.all_names(), "tag_chips": wants.CHIPS, "picked_colors": [planner.COLOR_NAMES[x] for x in colors],
        # Colors the commander can't play: another one has to lead.
        "outside": [planner.COLOR_NAMES[x] for x in colors if x not in plan.identity],
    })


def _better_options(request, deck):
    """Owned cards that do a deck card's job for the same mana or less and are played far more."""
    slots = list(deck.slots.select_related("card", "card__default_printing"))
    include_used = request.GET.get("used") == "1"
    swaps = better_options(deck, slots, deck_identity(deck), include_used=include_used)
    if swaps:
        reasons = deck_reasons(deck, [c for s in swaps for c in (s["in"], s["out"])])
        for s in swaps:
            s["gain"], s["lose"] = reasons.why_swap(s["in"], s["out"])
    return render(request, "decks/upgrades.html", {"deck": deck, "include_used": include_used, "swaps": swaps})


@require_POST
def plan_mark(request, pk):
    """Keep a card in the deck, or stop suggesting one; doing it again undoes it."""
    deck = _get_deck(request, pk)
    card = str(as_uuid(request.POST.get("card")))
    name = "plan_skip" if request.POST.get("what") == "skip" else "plan_keep"
    marked = list(getattr(deck, name))
    marked.remove(card) if card in marked else marked.append(card)
    setattr(deck, name, marked[-300:])
    deck.save(update_fields=[name])
    return redirect(local_next(request) or reverse("decks:plan", args=[deck.pk]))


@require_POST
@transaction.atomic
def plan_apply(request, pk):
    """The ticked swaps: put the cards to buy on a wish list, or change the deck."""
    deck = _get_deck(request, pk)
    pairs = []
    for value in request.POST.getlist("swap")[:200]:
        out, _, into = value.partition("|")
        pairs.append((as_uuid(out) if out else None, as_uuid(into) if into else None))
    leader = None
    if request.POST.get("commander"):
        leader = get_object_or_404(Card, pk=as_uuid(request.POST["commander"]))
        if not leader.can_be_commander:
            messages.error(request, f"{leader.name} can't be a commander.")
            return redirect("decks:plan", pk=deck.pk)
    if not pairs and not leader:
        messages.error(request, "Tick at least one swap first.")
        return redirect("decks:plan", pk=deck.pk)
    if request.POST.get("do") == "swap":
        added, cut = planner.apply(deck, pairs, leader)
        if leader:
            deck.plan_commander = None
            deck.save(update_fields=["plan_commander"])
        messages.success(request, (f"{leader.name} leads the deck now. " if leader else "") + f"Added {added} and took out {cut}. The old list is in the deck's History.")
        return redirect("decks:view", pk=deck.pk)
    if leader:
        pairs.append((None, leader.pk))
    wanted = [str(a) for _, a in pairs if a]
    used = ownership.usage(deck.owner, wanted)
    free = {cid for cid, n in ownership.owned_counts(deck.owner, wanted).items() if n > (used[cid].used if cid in used else 0)}
    wishlist = wishlists.deck_list(deck)
    on_list = set(wishlist.items.values_list("card_id", flat=True))
    cards = [c for c in Card.objects.filter(pk__in=[a for _, a in pairs if a])
             if not c.is_basic_land and str(c.pk) not in free and c.pk not in on_list]
    for card in cards:
        wishlists.add(wishlist, card)
    if cards:
        messages.success(request, f"Added {len(cards)} card{'' if len(cards) == 1 else 's'} to “{wishlist.title}”.")
    else:
        messages.info(request, "Nothing new to buy: you own those cards or they're already on the list.")
    return redirect("collection:wishlist", pk=wishlist.pk)


def deck_combos(request, pk):
    deck = _get_deck(request, pk)
    slots = list(deck.slots.select_related("card"))
    have, close = combos.find(deck, slots, limit=NEAR_LIMIT)
    texts = dict((c.pk, c) for c in Combo.objects.filter(pk__in=[f.combo.pk for f in have + close]))
    for f in have + close:
        f.combo = texts[f.combo.pk]
    near = combos.by_missing([f for f in close if f.certain])
    maybe = combos.by_missing([f for f in close if not f.certain])
    missing = [*near, *(c for c in maybe if c not in near)]
    price = {} if deck.on_arena else wishlists.cheapest([c.pk for c in missing])
    owned = {str(c) for c in _arena_ids(deck)} if deck.on_arena else ownership.owned_counts(deck.owner, [str(c.pk) for c in missing])

    def rows(groups):
        return [{"card": c, "found": found, "price": price.get(c.pk), "owned": str(c.pk) in owned} for c, found in groups.items()]

    return render(request, "decks/combos.html", {
        "deck": deck, "have": [f for f in have if f.certain], "have_maybe": [f for f in have if not f.certain], "loaded": Combo.objects.exists(), "limit": NEAR_LIMIT, "capped": sum(f.certain for f in close) >= NEAR_LIMIT,
        "near": rows(near), "maybe": rows(maybe),
        "low_bracket": bool(deck.target_bracket and deck.target_bracket <= settings.COMMANDER_BRACKET_NO_TWO_CARD_COMBOS),
    })


def _arena_ids(deck):
    from .arena import counts

    return counts(deck.owner)
