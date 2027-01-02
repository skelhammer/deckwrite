"""Local card search over synced data, so it works offline."""

import re

from django import forms
from django.contrib.postgres.search import TrigramSimilarity
from django.core.cache import cache
from django.db.models import Case, Count, Exists, F, IntegerField, OuterRef, Q, Subquery, Value, When
from django.db.models.functions import Cast, Least
from django.utils import timezone

from . import glossary
from .models import COMMANDER_LINE, COMMANDER_SHIP, Card, CardTag, OracleTag, Printing, SyncLog

COLOR_CHOICES = [("W", "White"), ("U", "Blue"), ("B", "Black"), ("R", "Red"), ("G", "Green"), ("C", "Colorless")]
# How the chosen colors are meant.
COLOR_MODES = [
    ("exact", "Exactly these colors"),
    ("within", "These colors or fewer"),
    ("all", "These colors and maybe more"),
    ("any", "At least one of these"),
]
COLOR_COUNTS = [("", "Any number"), ("0", "Colorless"), ("1", "One color"), ("2", "Two colors"), ("3", "Three colors"), ("4", "Four colors"),
                ("5", "All five"), ("multi", "Two or more")]
FORMATS = [
    ("commander", "Commander"), ("standard", "Standard"), ("pioneer", "Pioneer"), ("modern", "Modern"), ("legacy", "Legacy"), ("vintage", "Vintage"),
    ("pauper", "Pauper"), ("oathbreaker", "Oathbreaker"), ("brawl", "Historic Brawl"), ("standardbrawl", "Standard Brawl"), ("historic", "Historic"),
    ("timeless", "Timeless"), ("alchemy", "Alchemy"), ("duel", "Duel Commander"), ("paupercommander", "Pauper Commander"), ("predh", "PreDH"),
    ("tlr", "Tiny Leaders"), ("competitivebrawl", "Competitive Brawl"), ("gladiator", "Gladiator"), ("premodern", "Premodern"),
    ("oldschool", "Old School"), ("penny", "Penny Dreadful"),
]
FORMAT_CHOICES = [("", "Any format")] + [(key, f"{name} legal") for key, name in FORMATS]
# Formats led by a commander: one picked there has to be legal there, instead of in Commander.
LED = ("commander", "oathbreaker", "brawl", "standardbrawl", "duel", "paupercommander", "predh", "tlr", "competitivebrawl")
KINDS = ["Creature", "Instant", "Sorcery", "Artifact", "Enchantment", "Planeswalker", "Land", "Battle"]
ALSO = ["Legendary", "Basic", "Snow", "Equipment", "Aura", "Vehicle", "Saga", "Kindred"]
STATUS_CHOICES = [("", "Legal in"), ("banned", "Banned in"), ("restricted", "Restricted in"), ("not_legal", "Not legal in")]
RARITIES = [("common", "Common"), ("uncommon", "Uncommon"), ("rare", "Rare"), ("mythic", "Mythic")]
# How a card is laid out: {key: (name, Scryfall's layouts)}
SHAPES = {
    "normal": ("Normal", ["normal"]), "saga": ("Saga", ["saga"]),
    "double": ("Double-faced", ["transform", "modal_dfc", "meld"]), "adventure": ("Adventure", ["adventure"]), "split": ("Split", ["split"]),
    "flip": ("Flip", ["flip"]), "mutate": ("Mutate", ["mutate"]), "leveler": ("Level up", ["leveler"]), "class": ("Class", ["class"]),
    "case": ("Case", ["case"]), "prototype": ("Prototype", ["prototype"]), "prepare": ("Prepare", ["prepare"]),
}
SET_MODES = [("", "In this set"), ("not", "Not in this set"), ("first", "First printed in")]
SYMBOLS = {"cost": "WUBRGCX", "text": "TWUBRGC"}  # offered beside the boxes that take mana symbols
VERSUS = {"power": ("Power is higher", "gt"), "even": ("They're equal", "exact"), "toughness": ("Toughness is higher", "lt")}
SORT_CHOICES = [
    ("", "Best match"),
    ("popular", "Most played (EDHREC)"),
    ("name", "Name"),
    ("mv", "Mana value, lowest"),
    ("mv_high", "Mana value, highest"),
    ("price", "Price, lowest"),
    ("price_high", "Price, highest"),
    ("power", "Power, highest"),
    ("toughness", "Toughness, highest"),
    ("color", "Color"),
    ("rarity", "Rarity, highest"),
    ("newest", "Newest"),
    ("oldest", "Oldest"),
]
# Settings of another filter, which filter nothing by themselves.
HOW = ("sort", "cmode", "cwhat", "status", "cost_exact", "odd", "setmode", "each")
# The filters kept in closed groups on the page, which open when one of theirs is in use.
GROUPS = {
    "size": ("cost", "mv_min", "mv_max", "power_min", "power_max", "tough_min", "tough_max", "versus", "loyal_min", "loyal_max", "produces"),
    "price": ("min_price", "max_price", "owned", "deck", "arena", "paper"),
    "print": ("set", "number", "rarity", "finish", "artist", "since", "until", "reserved"),
    "more": ("keyword", "tag", "shape", "vanilla", "game_changer"),
}


def is_set(value):
    """Whether a filter is in use: a 0 is, an empty box or an unticked one isn't."""
    return value is not None and value is not False and value != "" and value != []


class CardSearchForm(forms.Form):
    q = forms.CharField(label="Name", required=False)
    text = forms.CharField(label="Rules text", required=False)
    type = forms.CharField(label="Type", required=False)
    keyword = forms.CharField(label="Keyword", required=False)
    kind = forms.MultipleChoiceField(label="Card type", choices=[(k, k) for k in KINDS], required=False)
    also = forms.MultipleChoiceField(label="Also", choices=[(k, k) for k in ALSO], required=False)
    colors = forms.MultipleChoiceField(label="Colors", choices=COLOR_CHOICES, required=False, widget=forms.CheckboxSelectMultiple)
    cmode = forms.ChoiceField(label="Match", choices=COLOR_MODES, required=False)
    cwhat = forms.ChoiceField(label="Look at", choices=[("", "Color identity"), ("card", "The card's own colors")], required=False)
    ncolors = forms.ChoiceField(label="How many colors", choices=COLOR_COUNTS, required=False)
    mv_min = forms.DecimalField(label="MV from", required=False, min_value=0, max_digits=4, decimal_places=1)
    mv_max = forms.DecimalField(label="MV to", required=False, min_value=0, max_digits=4, decimal_places=1)
    power_min = forms.IntegerField(label="Power from", required=False)
    power_max = forms.IntegerField(label="Power to", required=False)
    tough_min = forms.IntegerField(label="Toughness from", required=False)
    tough_max = forms.IntegerField(label="Toughness to", required=False)
    loyal_min = forms.IntegerField(label="Loyalty from", required=False)
    loyal_max = forms.IntegerField(label="Loyalty to", required=False)
    versus = forms.ChoiceField(label="Power against toughness", choices=[("", "Either way")] + [(k, v[0]) for k, v in VERSUS.items()], required=False)
    cost = forms.CharField(label="Mana cost", required=False, max_length=60)
    cost_exact = forms.BooleanField(label="Exactly this cost", required=False)
    produces = forms.ChoiceField(label="Makes mana", choices=[("", "Any card"), ("any", "Any color or kind")] + COLOR_CHOICES, required=False)
    format = forms.ChoiceField(label="Legal in", choices=FORMAT_CHOICES, required=False)
    status = forms.ChoiceField(label="Legality", choices=STATUS_CHOICES, required=False)
    odd = forms.BooleanField(label="Show cards no format allows", required=False)
    shape = forms.ChoiceField(label="Layout", choices=[("", "Any layout")] + [(k, v[0]) for k, v in SHAPES.items()], required=False)
    vanilla = forms.BooleanField(label="No rules text", required=False)
    tag = forms.CharField(label="Tag", required=False)
    min_price = forms.DecimalField(label="Min price ($)", required=False, min_value=0, max_digits=8, decimal_places=2)
    max_price = forms.DecimalField(label="Max price ($)", required=False, min_value=0, max_digits=8, decimal_places=2)
    commander = forms.BooleanField(label="Can be a commander", required=False)
    game_changer = forms.BooleanField(label="Game Changers only", required=False)
    role = forms.ChoiceField(label="Job", required=False)
    rarity = forms.MultipleChoiceField(label="Rarity", required=False, choices=RARITIES)
    finish = forms.ChoiceField(label="Comes in", required=False, choices=[("", "Any finish"), ("foil", "Foil"), ("etched", "Etched foil"), ("nonfoil", "Non-foil")])
    number = forms.CharField(label="Collector number", required=False, max_length=20)
    since = forms.DateField(label="First printed since", required=False, widget=forms.DateInput(attrs={"type": "date"}))
    until = forms.DateField(label="First printed before", required=False, widget=forms.DateInput(attrs={"type": "date"}))
    set = forms.CharField(label="Set", required=False)
    setmode = forms.ChoiceField(label="How to use the set", choices=SET_MODES, required=False)
    each = forms.BooleanField(label="List every printing", required=False)
    artist = forms.CharField(label="Artist", required=False)
    reserved = forms.BooleanField(label="On the Reserved List", required=False)
    owned = forms.ChoiceField(label="My collection", choices=[("", "All cards"), ("on", "Cards I own"), ("free", "Cards I own in no deck"), ("no", "Cards I don't own")], required=False)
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
        value = ", ".join(("" if wanted else "-") + name.lower().replace(" ", "-") for wanted, name in listed(self.cleaned_data["tag"]))
        for _wanted, name in listed(value):
            if not find_tag(name):
                raise forms.ValidationError(f"No tag called {name!r}. Pick one from the list.")
        return value

    def clean_cost(self):
        value = self.cleaned_data["cost"].strip()
        if value and not cost_symbols(value):
            raise forms.ValidationError("Write a mana cost like 2BB or {2}{B}{B}, with {B/R} for a hybrid symbol.")
        return value

    def problems(self):
        """What's wrong with a typed filter, to show above the results."""
        return [e for field in ("tag", "cost") for e in self.errors.get(field, [])] if self.is_bound else []

    @property
    def formats(self):
        """The format choices on the page, where the box beside them says "Legal in"."""
        return [("", "any format"), *FORMATS]

    @property
    def symbols(self):
        return {box: ["{%s}" % s for s in letters] for box, letters in SYMBOLS.items()}

    def has_criteria(self):
        data = self.cleaned_data
        return any(is_set(data.get(k)) for k in self.fields if k not in HOW)

    def color_mode(self):
        """The mode to show. Links and searches saved before there was a choice meant "or fewer"."""
        return self["cmode"].value() or ("within" if self["colors"].value() else "exact")

    def groups(self):
        """{group: whether one of its filters is in use}"""
        return {name: any(is_set(self[f].value()) for f in fields) for name, fields in GROUPS.items()}

    def active(self):
        """[(field, label)] for each filter in use, shown as removable chips."""
        data, out = self.cleaned_data, []
        choice = lambda k: dict(self.fields[k].choices).get(data[k], data[k])  # noqa: E731
        labels = {
            "text": lambda v: f"Says “{v}”", "type": lambda v: f"Type: {v}", "tag": lambda v: f"Tag: {v}", "keyword": lambda v: f"Keyword: {v}",
            "mv_min": lambda v: f"Mana value {v:g} or more", "mv_max": lambda v: f"Mana value {v:g} or less",
            "max_price": lambda v: f"Up to ${v:g}", "since": lambda v: f"New since {v:%b} {v.day}, {v.year}",
            "min_price": lambda v: f"${v:g} or more", "until": lambda v: f"Older than {v:%b} {v.day}, {v.year}",
            "power_min": lambda v: f"Power {v} or more", "power_max": lambda v: f"Power {v} or less",
            "tough_min": lambda v: f"Toughness {v} or more", "tough_max": lambda v: f"Toughness {v} or less",
            "set": lambda v: f"{dict(SET_MODES)[data['setmode']]}: {v}" if data.get("setmode") else f"Set: {v}", "artist": lambda v: f"Art by {v}", "kind": lambda v: " or ".join(v), "also": lambda v: " ".join(v),
            "ncolors": lambda v: choice("ncolors"), "produces": lambda v: "Makes mana" if v == "any" else f"Makes {choice('produces').lower()} mana",
            "loyal_min": lambda v: f"Loyalty {v} or more", "loyal_max": lambda v: f"Loyalty {v} or less",
            "cost": lambda v: f"Costs {'exactly ' if data.get('cost_exact') else ''}{''.join('{%s}' % s for s in cost_symbols(v))}{'' if data.get('cost_exact') else ' or more'}",
            "format": lambda v: f"{dict(STATUS_CHOICES)[data['status']]} {dict(FORMATS)[v]}" if data.get("status") else choice("format"),
            "rarity": lambda v: " or ".join(dict(RARITIES)[r] for r in v), "number": lambda v: f"Number {v}", "finish": lambda v: f"Comes in {choice('finish').lower()}",
            "not_in": lambda v: f"Not in {choice('not_in')}", "deck": lambda v: f"Fits {choice('deck')}",
        }
        for key, field in self.fields.items():
            value = data.get(key)
            if key == "q" or key in HOW or not is_set(value):
                continue
            if key == "colors":
                names = dict(COLOR_CHOICES)
                how = {"exact": "Exactly ", "all": "At least ", "any": "Any of "}.get(data.get("cmode"), "")
                less = "" if how else " or fewer"
                out.append((key, how + ", ".join(names[c] for c in value) + less + (" (card color)" if data.get("cwhat") == "card" else "")))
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


def terms(text):
    """[(wanted, words)] of a typed filter: each word, or a "quoted phrase"; a minus in front leaves cards with it out."""
    if "," in (text or "") and '"' not in text:  # draw a card, flying
        return listed(text)
    return [(not minus, phrase or word) for minus, phrase, word in re.findall(r'(-?)(?:"([^"]+)"|([^\s"]+))', text or "") if phrase or word != "-"]


def listed(text):
    """[(wanted, name)] of names separated by commas; a minus in front leaves cards with it out."""
    names = [part.strip() for part in (text or "").split(",")]
    return [(not n.startswith("-"), n.lstrip("- ")) for n in names if n.lstrip("- ")]


def cost_symbols(text):
    """["2", "B", "B"] from "2BB" or "{2}{B}{B}", or [] if it isn't a mana cost."""
    text = re.sub(r"\s", "", text or "").upper()
    if not re.fullmatch(r"(\{[0-9A-Z/]+\}|[0-9]+|[WUBRGCXYZS])+", text):
        return []
    return [braced or plain for braced, plain in re.findall(r"\{([^}]+)\}|([0-9]+|[A-Z])", text)]


def with_cost(qs, symbols, exact=False):
    """Cards whose first cost holds these symbols, as many times as given, and nothing else if ``exact``."""
    for symbol in set(symbols):
        one = re.escape("{%s}" % symbol)
        qs = qs.filter(mana_cost__regex=r"^(?:(?! // ).)*?" + r"(?:%s(?:(?! // ).)*){%d}" % (one, symbols.count(symbol)))
    if exact:
        qs = qs.filter(mana_cost__regex=r"^(?:\{[^}]+\}){%d}(?: //|$)" % len(symbols))
    return qs


def playable(qs):
    """Without cards no format allows: planes, schemes, joke cards. New ones not out yet stay."""
    somewhere = Q(legalities={})  # nothing known yet
    for key, _name in FORMATS:
        for status in ("legal", "restricted", "banned"):
            somewhere |= Q(legalities__contains={key: status})
    return qs.filter(somewhere | Q(first_released_at__gt=timezone.localdate()))


def legal_in(key):
    return Q(legalities__contains={key: "legal"}) | Q(legalities__contains={key: "restricted"})


def with_colors(qs, colors, mode, field="color_identity"):
    """Cards of these colors: exactly them, them or fewer ("within", for a deck), them and maybe more, or any of them."""
    wanted = [c for c in colors if c != "C"]  # colorless is having none
    if not wanted:
        return qs.filter(**{field: []})
    if mode == "exact":
        return qs.filter(**{f"{field}__contains": wanted, f"{field}__contained_by": wanted})
    if mode == "all":
        return qs.filter(**{f"{field}__contains": wanted})
    if mode == "any":
        found = Q(**{f"{field}__overlap": wanted})
        return qs.filter(found | Q(**{field: []}) if "C" in colors else found)
    return qs.filter(**{f"{field}__contained_by": wanted})


def _number(field):
    """Power or toughness as a number; cards with * or nothing there have none."""
    return Case(When(**{f"{field}__regex": r"^-?[0-9]+$"}, then=Cast(field, IntegerField())), default=None, output_field=IntegerField())


def in_set(name_or_code):
    name_or_code = name_or_code.strip()
    exact = Q(set_code__iexact=name_or_code) | Q(set_name__iexact=name_or_code)
    return exact if Printing.objects.filter(exact).exists() else Q(set_name__icontains=name_or_code)


def printed_as(data):
    """What one printing has to match, all at once: rare, in that set, by that artist."""
    printed = Q()
    if data.get("rarity"):
        printed &= Q(rarity__in=[data["rarity"]] if isinstance(data["rarity"], str) else data["rarity"])
    if data.get("finish"):
        printed &= Q(finishes__contains=[data["finish"]])
    if data.get("number"):
        printed &= Q(collector_number__iexact=data["number"].strip().lstrip("#"))
    if data.get("artist"):
        printed &= Q(artist__icontains=data["artist"].strip())
    if data.get("set") and data.get("setmode") != "not":
        printed &= in_set(data["set"])
    return printed


def search_printings(data, cards):
    """The printings of the cards found, one by one. ``cards`` comes from search_cards without a price limit."""
    qs = Printing.objects.filter(printed_as(data), card__in=cards.order_by().values("pk")).select_related("card")
    if data.get("set") and data.get("setmode") == "not":
        qs = qs.exclude(in_set(data["set"]))
    if data.get("set") and data.get("setmode") == "first":
        qs = qs.filter(released_at=F("card__first_released_at"))
    if data.get("paper"):
        qs = qs.filter(digital=False)
    qs = qs.annotate(cheapest=Least("price_retail", "price_retail_foil", "price_retail_etched"))
    if data.get("max_price") is not None:
        qs = qs.filter(cheapest__lte=data["max_price"])
    if data.get("min_price") is not None:
        qs = qs.filter(cheapest__gte=data["min_price"])
    name = (data.get("q") or "").strip()
    sort = data.get("sort") or ("relevance" if name else "name")
    order = {
        "relevance": [Case(When(card__name__iexact=name, then=Value(0)), When(card__name__istartswith=name, then=Value(1)), default=Value(2)),
                      F("card__edhrec_rank").asc(nulls_last=True)],
        "mv": ["card__mana_value"], "mv_high": ["-card__mana_value"],
        "price": [F("cheapest").asc(nulls_last=True)], "price_high": [F("cheapest").desc(nulls_last=True)],
        "power": [_number("card__power").desc(nulls_last=True)], "toughness": [_number("card__toughness").desc(nulls_last=True)],
        "color": [_color_order("card__colors"), "card__mana_value"], "rarity": [_rarity_order("rarity")],
        "popular": [F("card__edhrec_rank").asc(nulls_last=True)],
        "newest": [F("released_at").desc(nulls_last=True)], "oldest": [F("released_at").asc(nulls_last=True)],
    }.get(sort, [])
    return qs.order_by(*order, "card__name", "-released_at", "set_code", "collector_number")


def _color_order(field):
    return Case(*(When(**{field: [c]}, then=Value(n)) for n, c in enumerate("WUBRG")), When(**{field: []}, then=Value(6)), default=Value(5))


def _rarity_order(field):
    return Case(*(When(**{field: r}, then=Value(n)) for n, r in enumerate(("mythic", "rare", "uncommon", "common"))), default=Value(4))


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
    for field, text in (("oracle_text", data.get("text")), ("type_line", (data.get("type") or "").replace(",", " "))):
        for wanted, words in terms(text):
            found = Q(**{f"{field}__icontains": words})
            qs = qs.filter(found if wanted else ~found)
    if data.get("kind"):
        kinds = Q()
        for kind in data["kind"]:
            kinds |= Q(type_line__contains=kind)
        qs = qs.filter(kinds)
    for word in data.get("also") or ():  # all of them: a legendary Vehicle
        qs = qs.filter(type_line__contains=word)
    color_field = "colors" if data.get("cwhat") == "card" else "color_identity"
    if data.get("colors"):
        qs = with_colors(qs, data["colors"], data.get("cmode"), color_field)
    if data.get("ncolors"):
        n = data["ncolors"]
        qs = qs.filter(**({f"{color_field}__len__gte": 2} if n == "multi" else {f"{color_field}__len": int(n)}))
    for field, key in (("power", "power"), ("toughness", "tough"), ("loyalty", "loyal")):
        low, high = data.get(f"{key}_min"), data.get(f"{key}_max")
        if low is not None or high is not None or data.get("sort") == field or (data.get("versus") and field != "loyalty"):
            qs = qs.annotate(**{f"{field}_n": _number(field)})
        if low is not None:
            qs = qs.filter(**{f"{field}_n__gte": low})
        if high is not None:
            qs = qs.filter(**{f"{field}_n__lte": high})
    if data.get("versus"):
        qs = qs.filter(**{f"power_n__{VERSUS[data['versus']][1]}": F("toughness_n")})
    if data.get("cost"):
        qs = with_cost(qs, cost_symbols(data["cost"]), data.get("cost_exact"))
    if data.get("shape"):
        qs = qs.filter(layout__in=SHAPES[data["shape"]][1])
    if data.get("vanilla"):
        qs = qs.filter(oracle_text="", card_faces=[])
    if data.get("produces"):
        qs = qs.exclude(produced_mana=[]) if data["produces"] == "any" else qs.filter(produced_mana__contains=[data["produces"]])
    if data.get("mv_min") is not None:
        qs = qs.filter(mana_value__gte=data["mv_min"])
    if data.get("mv_max") is not None:
        qs = qs.filter(mana_value__lte=data["mv_max"])
    if data.get("format"):
        qs = qs.filter(Q(legalities__contains={data["format"]: data["status"]}) if data.get("status") else legal_in(data["format"]))
    for wanted, keyword in listed(data.get("keyword")):
        found = Q(keywords__overlap=glossary.spellings(keyword))
        qs = qs.filter(found if wanted else ~found)
    for wanted, slug in listed(data.get("tag")):
        tag = find_tag(slug)
        if tag:
            found = Q(oracle_id__in=cards_with_tag(tag))
            qs = qs.filter(found if wanted else ~found)
    if data.get("commander"):
        qs = qs.filter(Q(type_line__regex=COMMANDER_LINE) | Q(type_line__regex=COMMANDER_SHIP) & ~Q(power="") | Q(oracle_text__icontains="can be your commander"))
        if data.get("format") not in LED and not data.get("deck"):
            qs = qs.filter(legal_in("commander"))  # never one that's banned or can't be played there
    if data.get("game_changer"):
        qs = qs.filter(is_game_changer=True)
    if data.get("role"):
        qs = with_role(qs, data["role"])
    if data.get("set") and data.get("setmode") == "not":
        qs = qs.exclude(Exists(Printing.objects.filter(in_set(data["set"]), card=OuterRef("pk"))))
    printed = printed_as(data)
    if printed:
        if data.get("set") and data.get("setmode") == "first":
            printed &= Q(released_at=OuterRef("first_released_at"))
        qs = qs.filter(Exists(Printing.objects.filter(printed, card=OuterRef("pk"))))
    if data.get("reserved"):
        qs = qs.filter(is_reserved=True)
    if data.get("until"):
        qs = qs.filter(first_released_at__lt=data["until"])
    if data.get("since"):
        qs = qs.filter(first_released_at__gte=data["since"])
    if data.get("owned") and owner is not None:
        mine = Exists(OwnedCopy.objects.filter(owner=owner, printing__card=OuterRef("pk")))
        qs = qs.exclude(mine) if data["owned"] == "no" else qs.filter(mine)
        if data["owned"] == "free":
            qs = qs.exclude(Exists(DeckSlot.objects.filter(deck__owner=owner, card=OuterRef("pk"))))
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
    if data.get("min_price") is not None:
        qs = qs.filter(cheapest__gte=data["min_price"])

    sort = data.get("sort") or ("relevance" if name else "name")
    order = {
        "relevance": ["name_rank", F("edhrec_rank").asc(nulls_last=True), F("similarity").desc(nulls_last=True), "name"],
        "name": ["name"],
        "mv": ["mana_value", "name"],
        "mv_high": ["-mana_value", "name"],
        "price": [F("cheapest").asc(nulls_last=True), "name"],
        "price_high": [F("cheapest").desc(nulls_last=True), "name"],
        "power": [F("power_n").desc(nulls_last=True), "name"] if sort == "power" else [],
        "toughness": [F("toughness_n").desc(nulls_last=True), "name"] if sort == "toughness" else [],
        "color": [_color_order("colors"), "mana_value", "name"],
        "rarity": [_rarity_order("default_printing__rarity"), "name"],
        "oldest": [F("first_released_at").asc(nulls_last=True), "name"],
        "popular": [F("edhrec_rank").asc(nulls_last=True), "name"],
        "newest": [F("first_released_at").desc(nulls_last=True), "name"],
    }[sort]
    return qs.order_by(*order)
