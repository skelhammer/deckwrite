"""Local card search over synced data, so it works offline."""

import re

from django import forms
from django.contrib.postgres.search import TrigramSimilarity
from django.core.cache import cache
from django.db.models import Case, Count, Exists, F, OuterRef, Q, Subquery, Value, When
from django.db.models.functions import Least

from . import glossary
from .models import Card, CardTag, OracleTag, Printing, SyncLog

COLOR_CHOICES = [("W", "White"), ("U", "Blue"), ("B", "Black"), ("R", "Red"), ("G", "Green"), ("C", "Colorless")]
FORMAT_CHOICES = [
    ("", "Any format"),
    ("commander", "Commander legal"),
    ("standard", "Standard legal"),
    ("brawl", "Historic Brawl legal"),
    ("standardbrawl", "Standard Brawl legal"),
    ("historic", "Historic legal"),
    ("timeless", "Timeless legal"),
    ("alchemy", "Alchemy legal"),
]
SORT_CHOICES = [
    ("", "Best match"),
    ("name", "Name"),
    ("mv", "Mana value"),
    ("price", "Cheapest price"),
    ("popular", "EDHREC popularity"),
    ("newest", "Newest"),
]


def is_set(value):
    """Whether a filter is in use: a 0 is, an empty box or an unticked one isn't."""
    return value is not None and value is not False and value != "" and value != []


class CardSearchForm(forms.Form):
    q = forms.CharField(label="Name", required=False)
    text = forms.CharField(label="Rules text", required=False)
    type = forms.CharField(label="Type", required=False)
    keyword = forms.CharField(label="Keyword", required=False)
    colors = forms.MultipleChoiceField(
        label="Color identity within", choices=COLOR_CHOICES, required=False, widget=forms.CheckboxSelectMultiple
    )
    mv_min = forms.DecimalField(label="MV from", required=False, min_value=0, max_digits=4, decimal_places=1)
    mv_max = forms.DecimalField(label="MV to", required=False, min_value=0, max_digits=4, decimal_places=1)
    format = forms.ChoiceField(choices=FORMAT_CHOICES, required=False)
    tag = forms.CharField(label="Tag", required=False)
    max_price = forms.DecimalField(label="Max price ($)", required=False, min_value=0, max_digits=8, decimal_places=2)
    commander = forms.BooleanField(label="Can be a commander", required=False)
    game_changer = forms.BooleanField(label="Game Changers only", required=False)
    role = forms.ChoiceField(label="Job", required=False)
    rarity = forms.ChoiceField(
        label="Rarity",
        required=False,
        choices=[("", "Any rarity"), ("common", "Common"), ("uncommon", "Uncommon"), ("rare", "Rare"), ("mythic", "Mythic")],
    )
    since = forms.DateField(label="Printed since", required=False, widget=forms.DateInput(attrs={"type": "date"}))
    owned = forms.BooleanField(label="Only cards I own", required=False)
    arena = forms.BooleanField(label="On MTG Arena", required=False)
    paper = forms.BooleanField(label="Printed on paper", required=False)
    # Cards a deck could take: its colors, legal in its format, not in it yet.
    deck = forms.TypedChoiceField(label="Fits a deck", required=False, coerce=int, empty_value=None)
    not_in = forms.TypedChoiceField(label="Not in deck", required=False, coerce=int, empty_value=None)
    sort = forms.ChoiceField(choices=SORT_CHOICES, required=False)

    def __init__(self, *args, owner=None, **kwargs):
        super().__init__(*args, **kwargs)
        from collection.models import Deck
        from collection.roles import ANSWERS, BY_KEY, SHOWN

        self.fields["role"].choices = [("", "Any job")] + [(k, BY_KEY[k].label) for k in SHOWN + ANSWERS]
        decks = list(Deck.objects.filter(owner=owner).order_by("name").values_list("pk", "name")) if owner else []
        self.fields["deck"].choices = [("", "Any deck")] + decks
        self.fields["not_in"].choices = [("", "Any")] + decks

    def clean_tag(self):
        value = self.cleaned_data["tag"].strip().lower().replace(" ", "-")
        if value and not find_tag(value):
            raise forms.ValidationError(f"No tag called {value!r}. Pick one from the list.")
        return value

    def has_criteria(self):
        data = self.cleaned_data
        return any(is_set(data.get(k)) for k in self.fields if k != "sort")

    def active(self):
        """[(field, label)] for each filter in use, shown as removable chips."""
        data, out = self.cleaned_data, []
        choice = lambda k: dict(self.fields[k].choices).get(data[k], data[k])  # noqa: E731
        labels = {
            "text": lambda v: f"Says “{v}”", "type": lambda v: f"Type: {v}", "tag": lambda v: f"Tag: {v}", "keyword": lambda v: f"Keyword: {v}",
            "mv_min": lambda v: f"Mana value {v:g} or more", "mv_max": lambda v: f"Mana value {v:g} or less",
            "max_price": lambda v: f"Up to ${v:g}", "since": lambda v: f"New since {v:%b} {v.day}, {v.year}",
            "not_in": lambda v: f"Not in {choice('not_in')}", "deck": lambda v: f"Fits {choice('deck')}",
        }
        for key, field in self.fields.items():
            value = data.get(key)
            if key in ("q", "sort") or not is_set(value):
                continue
            if key == "colors":
                names = dict(COLOR_CHOICES)
                out.append((key, "Colors: " + ", ".join(names[c] for c in value)))
            elif key in labels:
                out.append((key, labels[key](value)))
            else:
                out.append((key, field.label if value is True else choice(key)))
        return out


def _sync_version():
    last = SyncLog.objects.filter(status=SyncLog.Status.SUCCESS).values_list("pk", flat=True).first()
    return last or 0


def _tag_key(text):
    return re.sub(r"[^a-z0-9]", "", text.lower())


def tag_lookup():
    """{normalized name: tag id} over every slug and alias, cached until the next sync.

    Normalizing drops spaces and dashes, so "board-wipe", "board wipe" and the
    alias "boardwipe" all find the same tag. Slugs win over aliases.
    """
    key = f"tag-lookup-{_sync_version()}"
    lookup = cache.get(key)
    if lookup is None:
        lookup = {}
        rows = list(OracleTag.objects.values_list("pk", "slug", "aliases"))
        for pk, _slug, aliases in rows:
            for alias in aliases:
                lookup.setdefault(_tag_key(alias), pk)
        for pk, slug, _aliases in rows:
            lookup[_tag_key(slug)] = pk
        cache.set(key, lookup, 60 * 60 * 24)
    return lookup


def find_tag(name):
    if not name:
        return None
    tag = OracleTag.objects.filter(slug=name).first()
    if tag:
        return tag
    pk = tag_lookup().get(_tag_key(name))
    return OracleTag.objects.filter(pk=pk).first() if pk else None


def tag_tree():
    """{tag_id: [child_ids]} for every tag, cached until the next sync."""
    key = f"tag-tree-{_sync_version()}"
    tree = cache.get(key)
    if tree is None:
        tree = {}
        for child, parent in OracleTag.parents.through.objects.values_list("from_oracletag_id", "to_oracletag_id"):
            tree.setdefault(parent, []).append(child)
        cache.set(key, tree, 60 * 60 * 24)
    return tree


def tag_with_descendants(tag):
    """The tag's id plus every sub-tag's id: "ramp" includes "mana-rock" and so on."""
    tree, seen, stack = tag_tree(), set(), [tag.pk]
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        stack.extend(tree.get(current, []))
    return seen


def cards_with_tag(tag):
    return CardTag.objects.filter(tag_id__in=tag_with_descendants(tag)).values("card_id")


def popular_tags(limit=400):
    """Most-used tags, for the tag picker. Cached until the next sync."""
    key = f"popular-tags-{_sync_version()}-{limit}"
    tags = cache.get(key)
    if tags is None:
        tags = list(
            OracleTag.objects.annotate(n=Count("cardtag")).filter(n__gte=20).order_by("-n").values_list("slug", flat=True)[:limit]
        )
        tags.sort()
        cache.set(key, tags, 60 * 60 * 24)
    return tags


def cheapest_price_expr():
    """Lowest retail price across a card's printings and finishes (Postgres LEAST skips NULLs)."""
    prices = (
        Printing.objects.filter(card=OuterRef("pk"))
        .annotate(p=Least("price_retail", "price_retail_foil", "price_retail_etched"))
        .filter(p__isnull=False)
        .order_by("p")
        .values("p")[:1]
    )
    return Subquery(prices)


def _words(text):
    """A Postgres regex matching the text as whole words: "one ring" matches "The One Ring", not "Ondu Rising"."""
    return r"\m" + re.escape(text) + r"\M"


def rank_by_name(qs, name):
    """Annotate name_rank: the exact name, then whole-word matches, then any card holding every word,
    then names merely containing the text. Ties go to the more played card (EDHREC rank)."""
    all_words, every_word = Q(), Q()
    for word in name.split():
        all_words &= Q(name__iregex=_words(word))
        every_word &= Q(name__icontains=word)
    return qs.annotate(
        name_rank=Case(
            When(name__iexact=name, then=Value(0)),
            # "atraxa" -> both Atraxas before "Atraxa's Fall".
            When(name__istartswith=f"{name},", then=Value(1)),
            When(name__iregex=_words(name), then=Value(2)),
            When(all_words, then=Value(3)),
            When(name__icontains=name, then=Value(4)),
            When(every_word, then=Value(5)),
            default=Value(6),
        )
    )


def with_role(qs, key):
    """Cards doing a job (ramp, draw...), by the same oracle tags the deck page counts with."""
    from collection.roles import BY_KEY, role_tags

    role = BY_KEY[key]
    wanted, never = role_tags()[key]
    qs = qs.filter(Exists(CardTag.objects.filter(card=OuterRef("pk"), tag_id__in=wanted)))
    if never:
        qs = qs.exclude(Exists(CardTag.objects.filter(card=OuterRef("pk"), tag_id__in=never)))
    if role.spells_only:
        qs = qs.exclude(Q(type_line__contains="Land") & ~Q(type_line__contains="Creature") & ~Q(type_line__contains="//"))
    for kind in role.skip_types:
        qs = qs.exclude(type_line__contains=kind)
    return qs


def fits_deck(qs, pk, owner):
    """Cards the owner's deck could take: within its commanders' colors, legal in its format, not in it yet."""
    from collection.models import Deck, DeckSlot

    deck = Deck.objects.filter(pk=pk, owner=owner).select_related("format").first()
    if deck is None:
        return qs
    commanders = deck.commanders()
    if commanders:
        qs = qs.filter(color_identity__contained_by=sorted({c for card in commanders for c in card.color_identity}))
    if deck.format.legality_key:
        qs = qs.filter(legalities__contains={deck.format.legality_key: "legal"})
    if deck.on_arena:
        qs = qs.exclude(arena_rarity="")
    return qs.exclude(Exists(DeckSlot.objects.filter(deck=deck, card=OuterRef("pk"))))


def search_cards(data, owner=None):
    from collection.models import DeckSlot, OwnedCopy

    qs = Card.objects.select_related("default_printing")
    name = (data.get("q") or "").strip()
    if name:
        every_word = Q()
        for word in name.split():
            every_word &= Q(name__icontains=word)
        qs = rank_by_name(
            qs.filter(every_word | Q(name__trigram_similar=name)).annotate(similarity=TrigramSimilarity("name", name)),
            name,
        )
    for word in (data.get("text") or "").split():
        qs = qs.filter(oracle_text__icontains=word)
    for word in (data.get("type") or "").split():
        qs = qs.filter(type_line__icontains=word)
    colors = data.get("colors")
    if colors:
        qs = qs.filter(color_identity__contained_by=list(colors))
    if data.get("mv_min") is not None:
        qs = qs.filter(mana_value__gte=data["mv_min"])
    if data.get("mv_max") is not None:
        qs = qs.filter(mana_value__lte=data["mv_max"])
    if data.get("format"):
        qs = qs.filter(legalities__contains={data["format"]: "legal"})
    if data.get("keyword"):
        qs = qs.filter(keywords__overlap=glossary.spellings(data["keyword"]))
    if data.get("tag"):
        tag = find_tag(data["tag"])
        if tag:
            qs = qs.filter(oracle_id__in=cards_with_tag(tag))
    if data.get("commander"):
        qs = qs.filter(
            Q(type_line__contains="Legendary", type_line__icontains="creature")
            | Q(oracle_text__icontains="can be your commander")
        )
    if data.get("game_changer"):
        qs = qs.filter(is_game_changer=True)
    if data.get("role"):
        qs = with_role(qs, data["role"])
    if data.get("rarity"):
        qs = qs.filter(Exists(Printing.objects.filter(card=OuterRef("pk"), rarity=data["rarity"])))
    if data.get("since"):
        qs = qs.filter(first_released_at__gte=data["since"])
    if data.get("owned") and owner is not None:
        qs = qs.filter(Exists(OwnedCopy.objects.filter(owner=owner, printing__card=OuterRef("pk"))))
    if data.get("arena"):
        qs = qs.exclude(arena_rarity="")
    if data.get("paper"):
        qs = qs.filter(Exists(Printing.objects.filter(card=OuterRef("pk"), digital=False)))
    if data.get("deck") and owner is not None:
        qs = fits_deck(qs, data["deck"], owner)
    if data.get("not_in") and owner is not None:
        qs = qs.exclude(Exists(DeckSlot.objects.filter(deck_id=data["not_in"], deck__owner=owner, card=OuterRef("pk"))))

    qs = qs.annotate(cheapest=cheapest_price_expr())
    if data.get("max_price") is not None:
        qs = qs.filter(cheapest__lte=data["max_price"])

    sort = data.get("sort") or ("relevance" if name else "name")
    order = {
        "relevance": ["name_rank", F("edhrec_rank").asc(nulls_last=True), F("similarity").desc(nulls_last=True), "name"],
        "name": ["name"],
        "mv": ["mana_value", "name"],
        "price": [F("cheapest").asc(nulls_last=True), "name"],
        "popular": [F("edhrec_rank").asc(nulls_last=True), "name"],
        "newest": [F("first_released_at").desc(nulls_last=True), "name"],
    }[sort]
    return qs.order_by(*order)
