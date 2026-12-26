"""The collection page's filters: what a copy is (binder, set, condition, foil...) and what its card does."""

import datetime as dt

from django import forms
from django.db.models import F, Sum
from django.utils import timezone

from cards.search import COLOR_CHOICES, is_set, search_cards

from .models import Condition, Deck, DeckSlot, Finish, OwnedCopy
from .roles import ANSWERS, BY_KEY, SHOWN

SORTS = {
    "name": ("Name", ["printing__card__name", "printing__set_code"]),
    "price": ("Price, highest first", [F("unit_price").desc(nulls_last=True), "printing__card__name"]),
    "cheap": ("Price, lowest first", [F("unit_price").asc(nulls_last=True), "printing__card__name"]),
    "value": ("Total value", [F("value").desc(nulls_last=True), "printing__card__name"]),
    "added": ("Recently added", ["-added_at", "printing__card__name"]),
    "popular": ("Most played", [F("printing__card__edhrec_rank").asc(nulls_last=True), "printing__card__name"]),
    "mv": ("Mana value", ["printing__card__mana_value", "printing__card__name"]),
    "set": ("Set", ["printing__set_code", "printing__collector_number"]),
}
# Filters that are about the card: the card search already knows them.
CARD_FIELDS = ("text", "type", "colors", "mv_min", "mv_max", "role", "commander", "deck")


class CollectionForm(forms.Form):
    q = forms.CharField(required=False)
    location = forms.CharField(required=False)
    deck = forms.TypedChoiceField(label="Fits a deck", required=False, coerce=int, empty_value=None)
    colors = forms.MultipleChoiceField(choices=COLOR_CHOICES, required=False)
    role = forms.ChoiceField(required=False, choices=[("", "Any job")] + [(k, BY_KEY[k].label) for k in SHOWN + ANSWERS])
    type = forms.CharField(required=False)
    text = forms.CharField(required=False)
    mv_min = forms.DecimalField(required=False, min_value=0, max_digits=4, decimal_places=1)
    mv_max = forms.DecimalField(required=False, min_value=0, max_digits=4, decimal_places=1)
    price_min = forms.DecimalField(required=False, min_value=0, max_digits=8, decimal_places=2)
    price_max = forms.DecimalField(required=False, min_value=0, max_digits=8, decimal_places=2)
    spare = forms.BooleanField(label="Not in any deck", required=False)
    dupes = forms.BooleanField(label="More than one copy", required=False)
    foil = forms.BooleanField(label="Foils only", required=False)
    commander = forms.BooleanField(label="Can be a commander", required=False)
    set = forms.CharField(required=False)
    rarity = forms.ChoiceField(required=False, choices=[
        ("", "Any rarity"), ("common", "Common"), ("uncommon", "Uncommon"), ("rare", "Rare"), ("mythic", "Mythic")])
    condition = forms.ChoiceField(required=False, choices=[("", "Any condition")] + list(Condition.choices))
    added = forms.TypedChoiceField(required=False, coerce=int, empty_value=None, choices=[
        ("", "Any time"), ("7", "Last 7 days"), ("30", "Last 30 days"), ("90", "Last 90 days")])

    def __init__(self, *args, owner, **kwargs):
        super().__init__(*args, **kwargs)
        self.owner = owner
        self.fields["deck"].choices = [("", "Any deck")] + list(
            Deck.objects.filter(owner=owner).order_by("name").values_list("pk", "name"))
        self.full_clean()  # a value that makes no sense is left out, not an error

    def used(self):
        return {k: v for k, v in self.cleaned_data.items() if is_set(v)}

    def chips(self):
        """[(field, label)] for each filter in use; the binder has its own heading."""
        labels = {
            "q": lambda v: f"Named “{v}”", "text": lambda v: f"Says “{v}”", "type": lambda v: f"Type: {v}",
            "colors": lambda v: "Colors: " + ", ".join(dict(COLOR_CHOICES)[x] for x in v), "deck": lambda v: f"Fits {self._choice('deck', v)}",
            "mv_min": lambda v: f"Mana value {v:g} or more", "mv_max": lambda v: f"Mana value {v:g} or less",
            "price_min": lambda v: f"${v:g} or more", "price_max": lambda v: f"Up to ${v:g}", "set": lambda v: f"Set: {v.upper()}",
            "added": lambda v: f"Added in the last {v} days",
        }
        return [(k, labels[k](v) if k in labels else self.fields[k].label if v is True else self._choice(k, v))
                for k, v in self.used().items() if k != "location"]

    def _choice(self, key, value):
        return {str(k): label for k, label in self.fields[key].choices}[str(value)]

    def apply(self, qs):
        """Filter copies annotated by ``views.owned_copies``."""
        f = self.used()
        for word in f.get("q", "").split():
            qs = qs.filter(printing__card__name__icontains=word)
        card = {k: f[k] for k in CARD_FIELDS if k in f}
        if card:
            qs = qs.filter(printing__card__in=search_cards(card, owner=self.owner).order_by().values("pk"))
        if "location" in f:
            qs = qs.filter(location="" if f["location"] == "-" else f["location"])
        if "set" in f:
            qs = qs.filter(printing__set_code=f["set"].lower())
        if "rarity" in f:
            qs = qs.filter(printing__rarity=f["rarity"])
        if "condition" in f:
            qs = qs.filter(condition=f["condition"])
        if "foil" in f:
            qs = qs.exclude(finish=Finish.NONFOIL)
        if "price_min" in f:
            qs = qs.filter(unit_price__gte=f["price_min"])
        if "price_max" in f:
            qs = qs.filter(unit_price__lte=f["price_max"])
        if "added" in f:
            qs = qs.filter(added_at__gte=timezone.now() - dt.timedelta(days=f["added"]))
        if "spare" in f:
            qs = qs.exclude(printing__card__in=DeckSlot.objects.filter(deck__owner=self.owner).values("card"))
        if "dupes" in f:
            several = (OwnedCopy.objects.filter(owner=self.owner).exclude(printing__card__type_line__startswith="Basic")
                       .values("printing__card").annotate(n=Sum("quantity")).filter(n__gt=1).values("printing__card"))
            qs = qs.filter(printing__card__in=several)
        return qs
