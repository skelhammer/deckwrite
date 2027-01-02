"""Card knowledge synced from Scryfall's bulk data. Nothing here is edited by hand."""

import re
from urllib.parse import quote

from django.contrib.postgres.fields import ArrayField
from django.contrib.postgres.indexes import GinIndex
from django.db import models
from django.utils import timezone

COLORS = ["W", "U", "B", "R", "G"]
# Front sides that can lead a deck: a legendary creature, or a legendary Vehicle or Spacecraft that has power and toughness.
COMMANDER_LINE = r"^[^/]*Legendary[^/]*Creature"
COMMANDER_SHIP = r"^[^/]*Legendary[^/]*(Vehicle|Spacecraft)"


class Card(models.Model):
    """One row per unique card (Scryfall Oracle ID), independent of printing."""

    oracle_id = models.UUIDField(primary_key=True)
    name = models.CharField(max_length=300, db_index=True)
    layout = models.CharField(max_length=40)
    mana_cost = models.CharField(max_length=100, blank=True)
    # Wide enough for joke cards (Gleemax is 1,000,000) and half-mana Un-cards.
    mana_value = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    type_line = models.CharField(max_length=300, blank=True)
    oracle_text = models.TextField(blank=True)
    colors = ArrayField(models.CharField(max_length=1), default=list, blank=True)
    color_identity = ArrayField(models.CharField(max_length=1), default=list, blank=True)
    keywords = ArrayField(models.CharField(max_length=100), default=list, blank=True)
    produced_mana = ArrayField(models.CharField(max_length=2), default=list, blank=True)
    power = models.CharField(max_length=10, blank=True)
    toughness = models.CharField(max_length=10, blank=True)
    loyalty = models.CharField(max_length=10, blank=True)
    legalities = models.JSONField(default=dict)
    is_game_changer = models.BooleanField(default=False)
    is_reserved = models.BooleanField(default=False)
    edhrec_rank = models.PositiveIntegerField(null=True, blank=True)
    # The lowest rarity the card has on MTG Arena (what a wildcard costs), or "" if it isn't on Arena.
    arena_rarity = models.CharField(max_length=10, blank=True)
    # Scryfall IDs of the tokens (and emblems) the card makes; see Token.
    tokens = models.JSONField(default=list, blank=True)
    # Per-face text and costs for double-faced, split and adventure cards.
    card_faces = models.JSONField(default=list, blank=True)
    # Earliest paper printing (Arena printing for Arena-only cards); used for "new since I stopped" suggestions.
    first_released_at = models.DateField(null=True, blank=True)
    # The printing Scryfall picked as representative, for images in search results.
    default_printing = models.ForeignKey(
        "Printing", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    tags = models.ManyToManyField("OracleTag", through="CardTag", related_name="cards")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        indexes = [
            GinIndex(name="card_name_trgm", fields=["name"], opclasses=["gin_trgm_ops"]),
            GinIndex(fields=["color_identity"], name="card_identity_gin"),
            GinIndex(fields=["legalities"], name="card_legalities_gin"),
        ]

    def __str__(self):
        return self.name

    def legality(self, format_key):
        return self.legalities.get(format_key, "not_legal")

    @property
    def can_be_commander(self):
        leads = re.match(COMMANDER_LINE, self.type_line) or (self.power and re.match(COMMANDER_SHIP, self.type_line))
        return bool(leads) or "can be your commander" in (self.oracle_text or "").lower()

    @property
    def arena_only(self):
        """Never printed on paper: its only printings are Arena ones."""
        return bool(self.default_printing and self.default_printing.digital)

    @property
    def is_basic_land(self):
        return self.type_line.startswith("Basic ") or "— Basic" in self.type_line

    @property
    def identity_display(self):
        return "".join(c for c in COLORS if c in self.color_identity) or "C"


class Printing(models.Model):
    """One row per paper printing, plus the Arena printings of cards that only exist on MTG Arena
    (``digital``), which can't be owned on paper. Prices are per printing."""

    class Rarity(models.TextChoices):
        COMMON = "common"
        UNCOMMON = "uncommon"
        RARE = "rare"
        MYTHIC = "mythic"
        SPECIAL = "special"
        BONUS = "bonus"

    scryfall_id = models.UUIDField(primary_key=True)
    card = models.ForeignKey(Card, on_delete=models.CASCADE, related_name="printings")
    set_code = models.CharField(max_length=10, db_index=True)
    set_name = models.CharField(max_length=200)
    collector_number = models.CharField(max_length=20)
    lang = models.CharField(max_length=5, default="en")
    rarity = models.CharField(max_length=10, choices=Rarity.choices)
    released_at = models.DateField(null=True, blank=True)
    finishes = ArrayField(models.CharField(max_length=10), default=list, blank=True)
    artist = models.CharField(max_length=200, blank=True)
    promo = models.BooleanField(default=False)
    digital = models.BooleanField(default=False)
    # Image URLs per face: [{"small": ..., "normal": ..., "large": ...}, ...]
    images = models.JSONField(default=list, blank=True)
    price_retail = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    price_retail_foil = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    price_retail_etched = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    # Store pages to buy this printing: {"tcgplayer": url}
    buy_links = models.JSONField(default=dict, blank=True)
    # TCGplayer's product numbers, to find its low, mid and market prices (cards/tcgplayer.py)
    tcgplayer_id = models.PositiveIntegerField(null=True, blank=True)
    tcgplayer_etched_id = models.PositiveIntegerField(null=True, blank=True)
    prices_as_of = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-released_at", "set_code", "collector_number"]
        indexes = [models.Index(fields=["set_code", "collector_number"], name="printing_set_number")]

    @property
    def scryfall_url(self):
        return f"https://scryfall.com/card/{quote(self.set_code)}/{quote(self.collector_number)}"

    def __str__(self):
        return f"{self.card.name} ({self.set_code.upper()} {self.collector_number})"

    def image_url(self, size="normal", face=0):
        try:
            urls = self.images[face]
        except (IndexError, KeyError, TypeError):
            return None
        url = urls.get(size)
        if url is None and size == "art_crop" and urls.get("normal"):
            # Scryfall serves every size under the same path; the sync stores only the card sizes.
            url = urls["normal"].replace("/normal/", "/art_crop/", 1)
        return url

    def price_for(self, finish="nonfoil"):
        """Retail price for a finish, falling back to another finish if that one has none."""
        prices = {
            "nonfoil": self.price_retail,
            "foil": self.price_retail_foil,
            "etched": self.price_retail_etched,
        }
        price = prices.get(finish)
        if price is None and finish == "etched":
            price = self.price_retail_foil
        return price

    @property
    def face_count(self):
        return len(self.images or [])


class OracleTag(models.Model):
    """A Scryfall Tagger oracle tag (e.g. ramp, board-wipe), with its hierarchy."""

    id = models.UUIDField(primary_key=True)
    slug = models.CharField(max_length=200, unique=True)
    label = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    aliases = ArrayField(models.CharField(max_length=200), default=list, blank=True)
    parents = models.ManyToManyField("self", symmetrical=False, related_name="children", blank=True)

    class Meta:
        ordering = ["slug"]
        indexes = [GinIndex(fields=["aliases"], name="oracletag_aliases_gin")]

    def __str__(self):
        return self.slug


class CardTag(models.Model):
    card = models.ForeignKey(Card, on_delete=models.CASCADE)
    tag = models.ForeignKey(OracleTag, on_delete=models.CASCADE)
    weight = models.CharField(max_length=20, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["card", "tag"], name="cardtag_unique")]


class SyncLog(models.Model):
    class Status(models.TextChoices):
        RUNNING = "running"
        SUCCESS = "success"
        FAILED = "failed"

    source = models.CharField(max_length=40)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.RUNNING)
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    rows_changed = models.PositiveIntegerField(default=0)
    # Short human-readable progress or error line shown on the Settings page.
    message = models.TextField(blank=True)
    # updated_at of each bulk file used, so an unchanged file can be skipped next time.
    source_versions = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-started_at"]

    def __str__(self):
        return f"{self.source} {self.status} {self.started_at:%Y-%m-%d %H:%M}"


class Token(models.Model):
    """A token or emblem printing that some card makes (Scryfall lists them as the card's related parts)."""

    scryfall_id = models.UUIDField(primary_key=True)
    name = models.CharField(max_length=200)
    type_line = models.CharField(max_length=300, blank=True)
    power = models.CharField(max_length=10, blank=True)
    toughness = models.CharField(max_length=10, blank=True)
    oracle_text = models.TextField(blank=True)
    images = models.JSONField(default=list, blank=True)

    def __str__(self):
        return self.name

    image_url = Printing.image_url

    @property
    def label(self):
        """How a deck list names it: "1/1 Hero", or the name alone for non-creatures."""
        if self.power or self.toughness:
            return f"{self.power}/{self.toughness} {self.name}"
        return self.name


class Set(models.Model):
    """A Magic set, from Scryfall's set list."""

    code = models.CharField(primary_key=True, max_length=10)
    name = models.CharField(max_length=200)
    set_type = models.CharField(max_length=40, blank=True)
    released_at = models.DateField(null=True, blank=True)
    card_count = models.PositiveIntegerField(default=0)
    parent_code = models.CharField(max_length=10, blank=True)
    icon_url = models.URLField(blank=True)
    digital = models.BooleanField(default=False)

    class Meta:
        ordering = ["-released_at", "name"]

    def __str__(self):
        return self.name


class Ruling(models.Model):
    """An official ruling or note on a card (Scryfall's rulings file)."""

    card = models.ForeignKey(Card, on_delete=models.CASCADE, related_name="rulings")
    source = models.CharField(max_length=20, blank=True)  # wotc / scryfall
    published_at = models.DateField(null=True, blank=True)
    comment = models.TextField()

    class Meta:
        ordering = ["published_at", "pk"]

    def __str__(self):
        return self.comment[:60]


class Precon(models.Model):
    """A deck as Wizards sold it: every theme deck, Commander deck, Secret Lair drop and so on.

    From MTGJSON's deck files (https://mtgjson.com), downloaded at sync time and never committed.
    """

    file_name = models.CharField(max_length=150, primary_key=True)  # MTGJSON's id for the deck
    name = models.CharField(max_length=200)
    set_code = models.CharField(max_length=12)
    kind = models.CharField(max_length=60)  # "Commander Deck", "Theme Deck", "Secret Lair Drop"...
    released_at = models.DateField(null=True, blank=True)
    card_count = models.PositiveIntegerField(default=0)
    unique_cards = models.PositiveIntegerField(default=0)
    cover = models.ForeignKey(Printing, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    loaded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-released_at", "name"]
        indexes = [models.Index(fields=["kind"])]

    def __str__(self):
        return self.name

    @property
    def has_commander(self):
        return self.cards.filter(board="commander").exists()


class PreconCard(models.Model):
    precon = models.ForeignKey(Precon, on_delete=models.CASCADE, related_name="cards")
    card = models.ForeignKey(Card, on_delete=models.CASCADE, related_name="+")
    printing = models.ForeignKey(Printing, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    board = models.CharField(max_length=10, default="main")  # commander / main / sideboard
    quantity = models.PositiveSmallIntegerField(default=1)
    finish = models.CharField(max_length=10, default="nonfoil")  # nonfoil / foil / etched

    class Meta:
        indexes = [models.Index(fields=["card"])]


class PricePoint(models.Model):
    """A printing's prices on one day. Kept for printings someone owns, wants or plays in a deck,
    from each card-data sync onward (Scryfall has no price history to download)."""

    printing = models.ForeignKey(Printing, on_delete=models.CASCADE, related_name="price_points")
    day = models.DateField()
    usd = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    usd_foil = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    usd_etched = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)

    class Meta:
        ordering = ["day"]
        constraints = [models.UniqueConstraint(fields=["printing", "day"], name="pricepoint_unique")]

    def price(self, finish="nonfoil"):
        return {"foil": self.usd_foil, "etched": self.usd_etched}.get(finish, self.usd)


TWO_CARD_END = re.compile(r"infinite|wins? the game|\block\b|(?:opponent|player) loses the game", re.I)


class Combo(models.Model):
    """A combo from Commander Spellbook (https://commanderspellbook.com), downloaded at sync time."""

    id = models.CharField(primary_key=True, max_length=250)  # Commander Spellbook's id
    identity = ArrayField(models.CharField(max_length=1), default=list)
    size = models.PositiveSmallIntegerField()  # how many different named cards it uses
    produces = ArrayField(models.CharField(max_length=300), default=list)
    needs = ArrayField(models.CharField(max_length=300), default=list)  # "any sacrifice outlet" and the like
    prerequisites = models.TextField(blank=True)
    mana_needed = models.CharField(max_length=300, blank=True)
    description = models.TextField(blank=True)
    popularity = models.PositiveIntegerField(default=0)  # decks on EDHREC that have it
    loaded_at = models.DateTimeField(default=timezone.now)

    def __str__(self):
        return self.id

    @property
    def url(self):
        return f"https://commanderspellbook.com/combo/{self.id}/"

    @property
    def two_card(self):
        """What brackets 1 to 3 leave out: two cards that win, loop or lock the game by themselves."""
        return self.size <= 2 and not self.needs and any(TWO_CARD_END.search(p) for p in self.produces)


class ComboCard(models.Model):
    combo = models.ForeignKey(Combo, on_delete=models.CASCADE, related_name="cards")
    card = models.ForeignKey(Card, on_delete=models.CASCADE, related_name="+")
    must_be_commander = models.BooleanField(default=False)


class StorePrice(models.Model):
    """What a store besides TCGplayer asks for a printing, near mint, and the cash it pays for one (only Card
    Kingdom says, and only while it's buying). Replaced at each card-data sync (cards/stores.py)."""

    class Store(models.TextChoices):
        CARD_KINGDOM = "cardkingdom", "Card Kingdom"
        MANA_POOL = "manapool", "Mana Pool"

    printing = models.ForeignKey(Printing, on_delete=models.CASCADE, related_name="store_prices")
    store = models.CharField(max_length=20, choices=Store.choices)
    price = models.DecimalField(max_digits=10, decimal_places=2, null=True)
    price_foil = models.DecimalField(max_digits=10, decimal_places=2, null=True)
    price_etched = models.DecimalField(max_digits=10, decimal_places=2, null=True)
    cash = models.DecimalField(max_digits=10, decimal_places=2, null=True)
    cash_foil = models.DecimalField(max_digits=10, decimal_places=2, null=True)
    cash_etched = models.DecimalField(max_digits=10, decimal_places=2, null=True)
    url = models.CharField(max_length=300, blank=True)
    url_foil = models.CharField(max_length=300, blank=True)
    as_of = models.DateTimeField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["printing", "store"], name="storeprice_unique")]

    def __str__(self):
        return f"{self.get_store_display()}: {self.printing_id}"


class TcgPrice(models.Model):
    """TCGplayer's low, mid and market price of a printing in one finish. Replaced daily (cards/tcgplayer.py)."""

    printing = models.ForeignKey(Printing, on_delete=models.CASCADE, related_name="tcg_prices")
    finish = models.CharField(max_length=10)
    low = models.DecimalField(max_digits=10, decimal_places=2, null=True)
    mid = models.DecimalField(max_digits=10, decimal_places=2, null=True)
    market = models.DecimalField(max_digits=10, decimal_places=2, null=True)
    as_of = models.DateTimeField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["printing", "finish"], name="tcgprice_unique")]

    def __str__(self):
        return f"{self.printing_id} ({self.finish})"
