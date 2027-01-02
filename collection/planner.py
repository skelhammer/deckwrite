"""The upgrade planner: what to put in a commander deck and what to take out for it, within a budget.

Each card gets a "fit" score: how many decks with this commander run it and how much more than other decks do
(EDHREC), how much it is played overall, and whether it shares the deck's own themes (a creature type or Scryfall
tags that many of its cards have), less a little for costing a lot of mana. A swap is worth the difference in fit, plus what it does for
the deck's jobs: filling a job that is short counts for much, piling onto one that is full counts against.
Swaps are picked one at a time, best first, each weighed against its price, then shown like for like. The picking stops when no
card left is clearly better. Lands are settled first, against
the mana check's target. Pieces of combos the deck already has, tutors for any card, and cards marked "keep", are never cut.

A player can also choose a theme (from EDHREC's, or a creature type) and another commander to try. Cards outside
the new commander's colors go first, then the deck is moved toward what decks of that theme play.
"""

from collections import Counter, defaultdict
from copy import copy
from dataclasses import dataclass, field
from decimal import Decimal

from django.conf import settings
from django.db.models import Count, Q, prefetch_related_objects

from cards.models import Card, CardTag, Combo, ComboCard, OracleTag

from . import ai, combos, edhrec, history, ownership, rules, wants, wishlists
from .mana import enters_tapped, mana_check, produces
from .models import DeckSlot, WishItem
from . import binders as binder_ops
from .roles import BY_KEY, SHOWN, card_roles, is_land, role_tags

DEFAULT_BUDGET = Decimal(50)
MAX_SWAPS = 15
MAX_REBUILD = 40  # when a theme or another commander is chosen
OFF_THEME_COST = 40  # points lost by a card nothing ties to the chosen theme
STAPLE, STAPLE_RANK = 20, 1000  # points for the most played cards of the format, down to none at this rank
KNOWN_RANK = 3000  # a card played less than this pays the whole OFF_THEME_COST; a staple hardly any
OBSCURE_RANK, OBSCURE = 15000, 0.3  # what its theme counts for, for a card this little played that the theme's decks don't run
WANTED = 30  # points for a card with a tag the player asked for more of, twice at most
LEAVING = 30  # points lost by a card in a color the player is moving away from
ANY_TUTOR = 25  # points for finding any card: good in every deck, whatever its theme
TYPICAL = 10  # a card is typical of a theme when its decks play it this much more than others do
SHARED = 15  # points for each further chosen theme a card is typical of
THEME_DECKS = 20  # a commander's theme page counts from this many decks
OFF_THEME = 0.5  # what a commander's popular cards count for when they aren't popular in the chosen theme
MIN_GAIN = 25
MIN_ADD, MIN_FILL = 35, 20  # the least fit worth suggesting a card for, and for one that fills a job the deck is short of
SHORT, OVER = 22, 4  # points for each card a job is short of, or over, its usual range
PRICE_WEIGHT = 40  # points lost by a card that takes the whole budget
ENOUGH = 0.35  # a spare card is offered as a fix when it's worth this much of the best one
LAND_TRIES = 3  # plans made to settle on a land count
LAND_BUDGET = Decimal("0.35")  # at most this much of the budget goes to lands
THEME_CARDS, THEME_LIFT = 5, 6  # a theme: a tag on at least 5 cards, 6 times as common as usual
TRIBE_CARDS = 8
COLOR_LEGENDS = 60  # legends looked at for commanders in chosen colors
THEME_MAX = 30
PER_THEME = 60  # popular cards looked at for each theme
# Tags about how a card is worded or templated, not what a deck does.
NOT_THEMES = {"alliteration", "namesake-spell", "single-english-word-name", "french-vanilla", "full-refund", "refund", "exile-self", "type-change", "noncreature-typal"}
PER_JOB = 40  # popular cards looked at for each job that is short
WILDCARD_COST = {"common": 1, "uncommon": 2, "rare": 6, "mythic": 9}
GROUPS = ("same", "land", "more", "fewer", "add", "cut")  # upgrades, better lands, more or fewer lands, open slots, too many cards
COLOR_NAMES = {"W": "white", "U": "blue", "B": "black", "R": "red", "G": "green"}
BASICS = {"W": "Plains", "U": "Island", "B": "Swamp", "R": "Mountain", "G": "Forest"}


@dataclass
class Swap:
    add: Card | None
    cut: Card | None
    price: Decimal = Decimal(0)
    owned: str = ""  # "spare", "basic", or the decks using it
    is_land: bool = False
    group: str = ""  # which part of the list it's shown in
    match: str = ""  # what the two cards have in common: "Removal for removal"
    why_add: list = field(default_factory=list)
    why_cut: list = field(default_factory=list)
    fills: str = ""  # the gap it helps with, set by Planner.by_need

    @property
    def buy(self):
        return bool(self.add) and self.owned not in ("spare", "basic")

    @property
    def key(self):
        return f"{self.cut.pk if self.cut else ''}|{self.add.pk if self.add else ''}"


def _front(card):
    return card.name.split(" // ")[0].lower()


def _kind(card):
    """What sort of card it is, for matching one with another."""
    front = card.type_line.split(" // ")[0]
    if is_land(card):
        return "Land"
    return next((k for k in ("Creature", "Planeswalker", "Artifact", "Enchantment") if k in front), "Spell")


def creature_types(card):
    """The creature types on a card's front face."""
    front = card.type_line.split(" // ")[0]
    return set(front.partition("—")[2].split()) if "Creature" in front else set()


@dataclass
class Theme:
    name: str
    points: float  # what a card of this theme gains in fit
    tag: int | None = None
    tribe: str = ""
    of: str = ""  # the chosen theme it was learned from


def deck_themes(cards):
    """What the deck is about: a creature type many of its creatures share, and Scryfall tags its cards share
    far more often than cards in general do. ``cards`` are the deck's cards without its lands."""
    themes = []
    creatures = [c for c in cards if "Creature" in c.type_line.split(" // ")[0]]
    tribes = Counter(t for c in creatures for t in creature_types(c))
    every = Card.objects.filter(type_line__contains="Creature").count()
    for tribe, n in tribes.most_common(2):
        share = n / len(creatures)
        usual = Card.objects.filter(type_line__contains="Creature").filter(type_line__contains=tribe).count() / every
        if n >= TRIBE_CARDS and share >= 0.3 and share >= 4 * usual:
            themes.append(Theme(f"{tribe} cards", min(30, 50 * share), tribe=tribe))
    counts = Counter(CardTag.objects.filter(card__in=[c.pk for c in cards]).values_list("tag_id", flat=True))
    jobs = set().union(*(wanted for wanted, _ in role_tags().values()))
    often = [t for t, n in counts.items() if n >= THEME_CARDS and t not in jobs]
    everywhere = dict(CardTag.objects.filter(tag__in=often).values_list("tag_id").annotate(n=Count("pk")))
    slugs = dict(OracleTag.objects.filter(pk__in=often).values_list("pk", "slug"))
    total = Card.objects.count()
    same_tribe = {f"typal-{t.tribe.lower()}" for t in themes}  # already counted as the creature type
    for tag in sorted(often, key=lambda t: -counts[t]):
        if counts[tag] / len(cards) >= THEME_LIFT * everywhere[tag] / total and slugs[tag] not in NOT_THEMES | same_tribe:
            name = slugs[tag].removeprefix("synergy-").removeprefix("typal-").replace("-", " ")
            themes.append(Theme(name, min(25, 100 * counts[tag] / len(cards)), tag=tag))
    return themes


class Planner:
    def __init__(self, deck, budget=None, cap=None, own_theme=True, chosen=(), commander=None, slots=None, owned_only=False, tune=None):
        self.deck, self.own_theme, self.chosen, self.owned_only = deck, own_theme, list(chosen), owned_only
        self.budget = DEFAULT_BUDGET if budget is None else Decimal(budget)
        self.cap = cap
        self.left = self.budget
        self.key = deck.format.legality_key
        # ``slots`` are given for a deck that isn't saved yet.
        self.slots = self.real_slots = list(deck.slots.select_related("card", "card__default_printing")) if slots is None else slots
        # Without a target the deck stays in the bracket its cards are in now.
        self.bracket = deck.target_bracket or (rules.check_deck(deck, self.real_slots).bracket or {}).get("low", 2)
        self.old_commanders = [s.card for s in self.slots if s.board == DeckSlot.Board.COMMANDER]
        self.commanders, self.new_commander = self.old_commanders, None
        if commander and commander not in self.old_commanders:
            self.commanders, self.new_commander = [commander], commander
            self.slots = [s for s in self.slots if s.board != DeckSlot.Board.COMMANDER
                          and not (s.board == DeckSlot.Board.MAIN and s.card_id == commander.pk)]
            self.slots.append(DeckSlot(deck=deck, card=commander, board=DeckSlot.Board.COMMANDER, quantity=1))
        self.identity = sorted(set().union(*(c.color_identity for c in self.commanders)))
        # The Plan page's choices: colors to stay in, tags to favor or leave out, and limits on swaps and mana value.
        tune = tune or {}
        self.colors = sorted(set(tune.get("colors") or self.identity) & set(self.identity)) or self.identity
        self.wanted = wants.tag_ids(tune.get("want", ()))
        self.avoid = set().union(*wants.tag_ids(tune.get("avoid", ())).values())
        self.most_swaps, self.top_cost = tune.get("most_swaps"), tune.get("top_cost")
        played = [s for s in self.slots if s.board != DeckSlot.Board.SIDEBOARD]
        # Cards the deck can't play (outside a new commander's colors, banned) go first; the rest is judged without them.
        self.must = [s.card for s in played for _ in range(s.quantity)
                     if s.board == DeckSlot.Board.MAIN and not s.house_rule and not self._legal(s.card)
                     and str(s.card_id) not in self.deck.plan_keep]
        gone = {c.pk for c in self.must}
        self.played = [s for s in played if s.board != DeckSlot.Board.MAIN or s.card_id not in gone]
        self.rows = self._load_rows()
        self.offline = self.rows is None
        self.targets = settings.COMMANDER_DECK_TARGETS if deck.format.deck_size >= 100 else {}
        self.swaps = []

    # ---------------------------------------------------------------- gathering

    def _load_rows(self):
        """{card front name: EDHREC row}. With chosen themes, their numbers come first: with this commander when
        enough people play it, else over all decks of the theme; the commander's other cards count for less. A card
        in more than one of the themes keeps its best row, and ``shared`` names the themes it's typical of."""
        rows = ai.popular_rows(self.deck, self.commanders)
        self.theme_rows = {}
        if not self.chosen:
            return rows
        self.rows_of = {t.name: self._rows_for(t) for t in self.chosen}
        for label, found in self.rows_of.items():
            for name, r in found.items():
                old = self.theme_rows.get(name)
                shared = [*(old["shared"] if old else []), *([label] if r["synergy"] >= TYPICAL else [])]
                best = r if not old or (r["share"] or 0) > (old["share"] or 0) else old
                self.theme_rows[name] = {**best, "shared": shared}
        if rows is None and not self.theme_rows:
            return None
        rows = {name: {**r, "weight": OFF_THEME if self.theme_rows else 1} for name, r in (rows or {}).items()}
        return {**rows, **self.theme_rows}

    def _rows_for(self, theme):
        rows = {}
        for fetch, source in ((lambda: edhrec.fetch_tag(theme.slug), f"{theme.name} decks"),
                              (lambda: edhrec.fetch_theme([c.name for c in self.commanders], theme.slug), f"{theme.name} decks with this commander")):
            try:
                found = ai.rows_by_name(fetch()[0])
            except edhrec.LookupFailed:
                continue
            if max((r["of"] for r in found.values()), default=0) >= THEME_DECKS:
                rows.update({name: {**r, "source": source} for name, r in found.items()})
        return rows

    @property
    def chosen_names(self):
        return " + ".join(t.name for t in self.chosen)

    @property
    def theme_labels(self):
        return list(dict.fromkeys(t.name for t in self.themes))

    def _learn_theme(self, chosen):
        """What a chosen theme looks like on cards, learned from the cards its decks play more than others do."""
        top = sorted((r for r in self.rows_of[chosen.name].values() if r["synergy"] >= 15), key=lambda r: -r["synergy"])[:60]
        cards = [c for c in Card.objects.filter(ai._names_filter({r["name"]: r for r in top})) if not is_land(c)] if top else []
        themes = [t for t in deck_themes(cards) if not (chosen.tribe and t.tribe)] if cards else []
        if chosen.tribe:
            typal = f"typal {chosen.tribe.lower()}"
            themes = [Theme(f"{chosen.tribe} cards", 30, tribe=chosen.tribe), *(t for t in themes if t.name not in (typal, chosen.tribe.lower()))]
        for t in themes:
            t.of = chosen.name
        return themes

    def _legal(self, card):
        return (card.legality(self.key) in ("legal", "restricted") and set(card.color_identity) <= set(self.identity)
                and (not self.deck.on_arena or bool(card.arena_rarity)))

    def _gather(self):
        in_deck = {s.card_id for s in [*self.slots, *self.real_slots]}
        options = {c.pk: c for c, _, _ in ai.popular_options(self.deck, in_deck, self.rows, self.commanders)} if self.rows else {}
        spare, _ = ai._spare_cards(self.deck, self.deck.owner, self.commanders)
        self.spare = {c.pk for c, _ in spare}
        options.update({c.pk: c for c, _ in spare})
        # Popular cards for each job the deck is short of, whether or not EDHREC lists them.
        pool = Card.objects.filter(color_identity__contained_by=self.identity, edhrec_rank__isnull=False).order_by("edhrec_rank")
        wanted_jobs = [k for k in SHOWN if k in self.targets and self.count[k] < self.targets[k][0]]
        for job in wanted_jobs:
            tags = role_tags()[job][0]
            for c in pool.filter(pk__in=CardTag.objects.filter(tag__in=tags).values("card"))[:PER_JOB]:
                options.setdefault(c.pk, c)
        for theme in self.themes:
            if theme.tribe:
                cards = pool.filter(Q(type_line__contains=theme.tribe) | Q(oracle_text__contains=theme.tribe))
            else:
                cards = pool.filter(pk__in=CardTag.objects.filter(tag=theme.tag).values("card"))
            for c in cards[:PER_THEME]:
                options.setdefault(c.pk, c)
        for tags in self.wanted.values():
            for c in pool.filter(pk__in=CardTag.objects.filter(tag__in=tags).values("card"))[:PER_THEME]:
                options.setdefault(c.pk, c)
        if not self.rows:
            for c in pool[:400]:
                options.setdefault(c.pk, c)

        have, close = combos.find(self.deck, self.played)
        self.protected = {c.pk for f in have for c in f.cards}
        self.near = combos.by_missing([f for f in close if f.certain])
        if self.bracket >= 4:
            for c in self.near:
                options.setdefault(c.pk, c)

        if self.owned_only:
            options = {pk: c for pk, c in options.items() if pk in self.spare}
        skip = set(self.deck.plan_skip)
        options = {pk: c for pk, c in options.items()
                   if pk not in in_deck and str(pk) not in skip and not c.is_basic_land and self._legal(c)}
        if set(self.colors) != set(self.identity):
            options = {pk: c for pk, c in options.items() if set(c.color_identity) <= set(self.colors)}
        if self.top_cost is not None:
            options = {pk: c for pk, c in options.items() if c.mana_value <= self.top_cost}
        if self.avoid:
            unwanted = set(CardTag.objects.filter(card__in=list(options), tag__in=self.avoid).values_list("card_id", flat=True))
            options = {pk: c for pk, c in options.items() if pk not in unwanted}
        self.roles.update(card_roles(options.values()))
        if self.key == "commander" and self.bracket <= settings.COMMANDER_BRACKET_NO_MASS_LAND_DENIAL:
            options = {pk: c for pk, c in options.items() if "land-denial" not in self.roles.get(pk, ())}
        self.now = {s.card_id: s.card for s in self.played}
        self.pairs = self._pairs(options) if self.key == "commander" and self.bracket <= settings.COMMANDER_BRACKET_NO_TWO_CARD_COMBOS else {}

        prices = {} if self.deck.on_arena else wishlists.cheapest(list(options))
        used = {} if self.deck.on_arena else ownership.usage(self.deck.owner, [str(pk) for pk in options])
        owned = {} if self.deck.on_arena else ownership.owned_counts(self.deck.owner, [str(pk) for pk in options])
        self.price, self.where = {}, {}
        for pk in list(options):
            if pk in self.spare:
                self.price[pk], self.where[pk] = Decimal(0), "spare"
            elif self.deck.on_arena:
                self.price[pk] = Decimal(0)
            elif pk in prices and (self.cap is None or prices[pk] <= self.cap):
                self.price[pk] = prices[pk]
                if owned.get(str(pk)) and str(pk) in used:
                    self.where[pk] = ", ".join(name for _, name, _ in used[str(pk)].decks)
            else:
                del options[pk]
        self.options = options

    def _pairs(self, options):
        """{card id: ids of the cards it makes a two-card combo with}, among these options and the deck's cards."""
        cards, pairs = {*options, *self.now}, defaultdict(set)
        links = defaultdict(set)
        for combo, card in ComboCard.objects.filter(combo__size__lte=2, combo__needs=[], card__in=cards).values_list("combo", "card"):
            links[combo].add(card)
        for combo in Combo.objects.filter(pk__in=links).only("size", "produces", "needs"):
            found = links[combo.pk]
            if combo.two_card and len(found) == combo.size:
                for card in found:
                    pairs[card] |= found
        return pairs

    def within_bracket(self, card):
        """Whether the deck, as it stands after the swaps so far, can take this card and stay in its bracket."""
        if self.key != "commander":
            return True
        changers = {c.name for c in self.now.values() if c.is_game_changer}
        if card.is_game_changer:
            most = settings.COMMANDER_BRACKET_GAME_CHANGERS.get(self.bracket)
            if most is not None and len(changers) >= most:
                return False
            fast, most = set(settings.COMMANDER_FAST_MANA), settings.COMMANDER_BRACKET_FAST_MANA.get(self.bracket)
            if card.name in fast and most is not None and len(changers & fast) >= most:
                return False
        if self.bracket <= settings.COMMANDER_BRACKET_NO_EXTRA_TURNS and "extra-turns" in self.roles.get(card.pk, ()):
            if any("extra-turns" in self.roles.get(pk, ()) for pk in self.now):
                return False
        pairs = self.pairs.get(card.pk, set())
        return pairs != {card.pk} and not (pairs - {card.pk}) & set(self.now)

    def _score(self, cards):
        """Fill self.fit, self.share and self.theme for these cards."""
        mine = defaultdict(set)
        if self.themes:
            tags = [t.tag for t in self.themes if t.tag]
            for card_id, tag in CardTag.objects.filter(card__in=[c.pk for c in cards], tag__in=tags).values_list("card_id", "tag_id"):
                mine[card_id].add(tag)
        asked = defaultdict(list)
        for name, tags in self.wanted.items():
            for pk in CardTag.objects.filter(card__in=[c.pk for c in cards], tag__in=tags).values_list("card_id", flat=True).distinct():
                asked[pk].append(name)
        for c in cards:
            self.asked[c.pk] = asked[c.pk]
            row = (self.rows or {}).get(_front(c))
            rank = c.edhrec_rank or 99999
            weight = row.get("weight", 1) if row else 0
            share, synergy = ((row["share"] or 0) * weight, row["synergy"] * weight) if row else (0, 0)
            if not self.rows:
                share = max(0, 50 - rank // 100)
            themes = [t for t in self.themes if (t.tag in mine[c.pk] if t.tag else
                      t.tribe in creature_types(c) or t.tribe in (c.oracle_text or ""))]
            self.row[c.pk], self.theme[c.pk] = row, list(dict.fromkeys(t.name for t in themes))
            # Each chosen theme counts on its own; the ones after the best count half.
            points = sorted((min(THEME_MAX, sum(t.points for t in themes if t.of == of)) for of in {t.of for t in themes}), reverse=True)
            both = max(0, len(row.get("shared", ())) - 1) if row else 0
            theme = sum(points[:1]) + sum(points[1:]) / 2
            if not row and rank > KNOWN_RANK:
                theme *= max(OBSCURE, 1 - (1 - OBSCURE) * (rank - KNOWN_RANK) / (OBSCURE_RANK - KNOWN_RANK))
            general = max(0, 15 - rank / 500) + STAPLE * max(0, 1 - rank / STAPLE_RANK) + ANY_TUTOR * ("any-tutor" in self.roles.get(c.pk, ()))
            self.fit[c.pk] = (share + max(0, synergy) * 0.5 + general + theme + SHARED * both
                              - 1.5 * max(0, float(c.mana_value) - 4))
            self.fit[c.pk] += WANTED * min(2, len(asked[c.pk])) - LEAVING * bool(set(c.color_identity) - set(self.colors))
            # For a creature type only the type itself counts, not a side theme such as lifegain.
            tribal = {t.name for t in self.chosen if t.tribe}
            on_theme = any(t.tribe or t.of not in tribal for t in themes)
            if self.theme_rows and _front(c) not in self.theme_rows and not on_theme:
                self.fit[c.pk] -= OFF_THEME_COST * min(1, rank / KNOWN_RANK)

    # ---------------------------------------------------------------- choosing

    def _job_change(self, adds, cuts):
        """What adding and cutting cards with these jobs does for the deck's balance."""
        total = 0
        for job in (adds | cuts) & set(self.targets):
            low, high = self.targets[job]
            n = self.count[job]
            m = n + (job in adds) - (job in cuts)
            total += SHORT * (max(0, low - n) - max(0, low - m)) + OVER * (max(0, n - high) - max(0, m - high))
        return total

    def _cost(self, pk):
        if pk in self.spare:
            return 0
        if self.deck.on_arena:
            return WILDCARD_COST.get(self.options[pk].arena_rarity, 6)
        return PRICE_WEIGHT * float(self.price[pk] / self.budget) if self.budget else 0

    def _best(self, adds, cuts):
        """The best (gain, add, cut); ``adds`` or ``cuts`` may be [None] to only fill or only trim."""
        best = (float("-inf"), None, None)
        none, memo = frozenset(), {}
        jobs = {c.pk: frozenset(self.roles.get(c.pk, ())) for c in [*adds, *cuts] if c}
        for a in adds:
            if a and (self.price[a.pk] > self.left or not self.within_bracket(a)):
                continue
            up = self.fit[a.pk] - self._cost(a.pk) if a else 0
            ja = jobs[a.pk] if a else none
            for c in cuts:
                jc = jobs[c.pk] if c else none
                if (ja, jc) not in memo:
                    memo[ja, jc] = self._job_change(ja, jc)
                gain = up - (self.fit[c.pk] if c else 0) + memo[ja, jc]
                if gain > best[0]:
                    best = (gain, a, c)
        return best

    def _cuttable(self):
        """Never a combo piece, nor a tutor that finds any card: it stands in for the best card in the deck."""
        return [c for c in self.spells.values() if c.pk not in self.protected and "any-tutor" not in self.roles.get(c.pk, ())]

    def _worth_adding(self):
        """The cards good enough to take another's place. When they run out the plan stops, whatever is left to spend."""
        short = {job for job, (low, _) in self.targets.items() if self.count[job] < low}
        return [c for c in self.options.values() if not is_land(c)
                and self.fit[c.pk] >= (MIN_FILL if short & self.roles.get(c.pk, set()) else MIN_ADD)]

    def _take(self, add, cut, land=False):
        must = cut is None and add is not None and self.must
        if must:  # a card that has to go anyway makes the room, a land for a land when there is one
            cut = next((c for c in self.must if is_land(c) == is_land(add)), self.must[0])
            self.must.remove(cut)
        swap = Swap(add, cut, is_land=land)
        if must:
            swap.why_cut = [self._why_must(cut)]
            cut = None
        ja, jc = (self.roles.get(c.pk, set()) if c else set() for c in (add, cut))
        if add:
            basic = add.is_basic_land
            swap.price = Decimal(0) if basic else self.price[add.pk]
            swap.owned = "basic" if basic else self.where.get(add.pk, "")
            swap.why_add = self._why_add(add, land, ja)
            self.left -= swap.price
            self.options.pop(add.pk, None)
            self.now[add.pk] = add
            self.protected |= {c.pk for f in self.near.get(add, []) for c in f.others}
        if cut:
            swap.why_cut = self._why_cut(cut, jc)
            self.spells.pop(cut.pk, None)
            if not cut.is_basic_land:
                self.now.pop(cut.pk, None)
        self.count.update(ja)
        self.count.subtract(jc)
        self.swaps.append(swap)

    def _why_must(self, card):
        outside = set(card.color_identity) - set(self.identity)
        return "outside the commander's colors" if outside else "not legal in this deck"

    def _why_add(self, card, land, jobs):
        why, row = [], self.row.get(card.pk)
        if land:
            why.append(f"lands: {self.lands} of about {self.land_target}")
        if row and row["share"]:
            extra = f", {row['synergy']}% more than other decks" if row["synergy"] >= 10 else ""
            why.append(f"in {row['share']}% of {row.get('source', 'decks with this commander')}{extra}")
        for job in SHOWN:
            if job in jobs and job in self.targets and self.count[job] < self.targets[job][0]:
                why.append(f"{BY_KEY[job].label.lower()} is short: {self.count[job]} of {self.targets[job][0]}")
        if self.theme.get(card.pk):
            why.append(f"fits the deck's theme ({', '.join(self.theme[card.pk][:2])})")
        if self.asked.get(card.pk):
            why.append(f"you asked for more: {', '.join(self.asked[card.pk][:2]).lower()}")
        if "any-tutor" in jobs:
            why.append("finds any card in the deck")
        if not land and card.edhrec_rank and card.edhrec_rank <= STAPLE_RANK // 2:
            why.append(f"a staple: number {card.edhrec_rank} of all Commander cards")
        elif not why and card.edhrec_rank:
            why.append(f"widely played (rank {card.edhrec_rank:,})")
        return why

    def _why_cut(self, card, jobs):
        why, row = [], self.row.get(card.pk)
        if is_land(card):
            return [f"lands: {self.lands}, more than the {self.land_target} it needs"]
        if leaving := [COLOR_NAMES[c] for c in card.color_identity if c not in self.colors]:
            why.append(f"{' and '.join(leaving)}, which you're moving away from")
        if row and row["share"]:
            why.append(f"in {row['share']}% of {row.get('source', 'decks with this commander')}")
        elif self.rows:
            why.append(f"not among the popular {' or '.join(t.name for t in self.chosen)} cards" if self.theme_rows else "not among this commander's popular cards")
        elif card.edhrec_rank:
            why.append(f"less played (rank {card.edhrec_rank:,})")
        for job in SHOWN:
            if job in jobs and job in self.targets and self.count[job] > self.targets[job][1]:
                why.append(f"plenty of {BY_KEY[job].label.lower()}: {self.count[job]}")
        if not jobs & set(SHOWN):
            why.append("none of the usual jobs")
        if self.rows and card.edhrec_rank and card.edhrec_rank > 10000:
            why.append(f"rarely played in any deck (rank {card.edhrec_rank:,})")
        if card.mana_value >= 6:
            why.append(f"costs {int(card.mana_value)} mana")
        return why

    def _land_steps(self, open_slots, over):
        """Bring the land count to the mana check's target. Returns the open slots and extra cards left."""
        short = self.land_target - self.lands
        # Of two equal choices the basic wins: it is free and never enters tapped.
        need = {r["color"]: r["need"] for r in self.mana["colors"]}
        have = {r["color"]: r["lands"] for r in self.mana["colors"]}
        allowance = self.left - self.budget * LAND_BUDGET

        def weakest():
            return min((c for c in self.colors if c in BASICS), key=lambda c: have.get(c, 0) / (need.get(c) or 1), default=None)

        # With a limit on the swaps, lands get at most half of them.
        most = short if self.most_swaps is None else min(short, open_slots + (self.most_swaps + 1) // 2)
        for _ in range(max(0, most) if short > 1 or open_slots else 0):
            best, value = None, 30
            for c in self.options.values():
                if is_land(c) and self.left - self.price[c.pk] >= allowance and self.price[c.pk] <= self.left:
                    v = (self.fit[c.pk] + 6 * len(produces(c, self.identity)) - self._cost(c.pk)
                         - (12 if enters_tapped(c) else 0))
                    if v > value and self.within_bracket(c):
                        best, value = c, v
            add = best or self.basics.get(weakest())
            cuts = [None] if open_slots > 0 else self._cuttable()
            if add is None or not cuts:
                break
            cut = None if open_slots > 0 else self._best([None], cuts)[2]
            open_slots -= open_slots > 0
            self._take(add, cut, land=True)
            self.lands += 1
            for c in produces(add, self.identity):
                have[c] = have.get(c, 0) + 1
        for _ in range(min(5, max(0, -short - 1), self.most_swaps if self.most_swaps is not None else 5)):  # too many: basics of the best-covered color go first
            held = [(have.get(col, 0) / (need.get(col) or 1), self.deck_basics[name]) for col, name in BASICS.items()
                    if self.deck_basics.get(name) and self.deck_basics[name][1] > 1]
            if not held:
                break
            entry = max(held, key=lambda h: h[0])[1]
            gain, add, _ = (0, None, None) if over > 0 else self._best([c for c in self.options.values() if not is_land(c)], [None])
            if add is None and over <= 0:
                break
            over -= over > 0
            self._take(add, entry[0])
            entry[1] -= 1
            self.lands -= 1
        return open_slots, over

    def prepare(self):
        """Judge the deck's cards and the ones it could add, without planning any swaps."""
        self.row, self.theme, self.fit, self.asked = {}, {}, {}, {}
        cards = [s.card for s in self.played]
        self.roles = dict(card_roles(cards))
        self.count = Counter()
        for s in self.played:
            for job in self.roles.get(s.card_id, ()):
                self.count[job] += s.quantity
        if self.chosen:
            self.themes = [t for chosen in self.chosen for t in self._learn_theme(chosen)]
        else:
            self.themes = deck_themes([c for c in cards if not is_land(c)]) if self.own_theme else []
        self._gather()
        self._price_commander()
        self._score([*cards, *self.options.values()])
        keep = set(self.deck.plan_keep)
        self.spells = {s.card_id: s.card for s in self.played
                       if s.board == DeckSlot.Board.MAIN and not is_land(s.card) and str(s.card_id) not in keep}
        self.mana = mana_check(self.deck, self.played, self.identity)
        names = {c.name: c for c in Card.objects.filter(name__in=BASICS.values(), type_line__startswith="Basic Land").select_related("default_printing")}
        self.basics = {col: names[name] for col, name in BASICS.items() if name in names}
        if not self.identity and (wastes := Card.objects.filter(name="Wastes").select_related("default_printing").first()):
            self.basics[None] = wastes  # the basic of a colorless deck
        self.lands, self.land_target = self.mana["lands"], self.mana["target"]
        return self

    def run(self):
        self.prepare()
        # How many lands suit the deck depends on its curve, which the swaps change. So plan, count what the finished
        # deck wants, and plan again with that number when it came out differently.
        start = {k: copy(v) if isinstance(v, list | dict | set) else v for k, v in vars(self).items()}
        target = self.mana["target"]
        for left in range(LAND_TRIES, 0, -1):
            self._swap(target)
            after = mana_check(self.deck, self.slots_after(), self.identity)
            if abs(after["lands"] - after["target"]) <= 1 or after["target"] == target or left == 1:
                break
            target = after["target"]
            vars(self).update({k: copy(v) if isinstance(v, list | dict | set) else v for k, v in start.items()})
        self._pair_up()
        self._note_combos()
        prefetch_related_objects([c for s in self.swaps for c in (s.add, s.cut) if c], "default_printing")
        return self

    # ---------------------------------------------------------------- one card at a time

    @property
    def open_slots(self):
        return max(0, self.deck.format.deck_size - sum(s.quantity for s in self.played) - len(self.must))

    def _know(self, cards):
        if new := [c for c in cards if c.pk not in self.fit]:
            self.roles.update(card_roles(new))
            self._score(new)

    def _land_value(self, card):
        return self.fit[card.pk] + 6 * len(produces(card, self.identity)) - 12 * enters_tapped(card)

    def worth(self, card):
        """What a card would do for this deck as it is now: how well it fits, and the gaps it fills."""
        self._know([card])
        value = self.fit[card.pk]
        if is_land(card):
            value = self._land_value(card) + (SHORT if self.mana["land_status"] == "low" else 0)
        else:
            value += self._job_change(self.roles.get(card.pk, set()), set())
        return value if self._legal(card) and self.within_bracket(card) else value - 1000

    def cuts_for(self, card, most=6):
        """The cards that could best make room for this one: [(card, why)], the best first."""
        self._know([card])
        if self.must:
            return [(c, [self._why_must(c)]) for c in self.must][:most]
        keep = set(self.deck.plan_keep)
        if is_land(card) and self.mana["land_status"] != "low":  # a land for a land
            held = {s.card_id: s for s in self.played if s.board == DeckSlot.Board.MAIN and is_land(s.card) and str(s.card_id) not in keep}
            out = [s.card for s in held.values() if not s.card.is_basic_land or s.quantity > 3]
            return [(c, self._why_land(c)) for c in sorted(out, key=self._land_value)[:most]]
        mine = self.roles.get(card.pk, set())

        def gain(cut):
            jobs = self.roles.get(cut.pk, set())
            like = 0 if is_land(card) else (15 * bool(mine & jobs & set(SHOWN)) + 8 * (_kind(card) == _kind(cut))
                                            - 2 * abs(float(card.mana_value - cut.mana_value)))
            return self._job_change(mine, jobs) - self.fit[cut.pk] + like

        found = [(c, self._why_cut(c, self.roles.get(c.pk, set()))) for c in sorted(self._cuttable(), key=gain, reverse=True)[:most]]
        if not is_land(card) and self.mana["land_status"] == "high":
            basics = [s for s in self.played if s.card.is_basic_land and s.quantity > 1 and str(s.card_id) not in keep]
            if basics:
                found = [(max(basics, key=lambda s: s.quantity).card, [f"lands: {self.lands}, more than the {self.land_target} it needs"]), *found][:most]
        return found

    def _why_land(self, card):
        makes = len(produces(card, self.identity))
        why = ["enters tapped"] if enters_tapped(card) else []
        if makes < len(self.identity):
            why.append(f"makes {makes or 'none'} of your {len(self.identity)} colors")
        return why or ["the least useful land here"]

    def basic_for(self, color=None):
        """The basic land the deck could use most, or the one of this color."""
        need = {r["color"]: r["lands"] / (r["need"] or 1) for r in self.mana["colors"]}
        return self.basics.get(color or min((c for c in self.identity if c in self.basics), key=lambda c: need.get(c, 9), default=None))

    def fixes(self, fits, most=6):
        """The best cards for which ``fits`` holds: those spare in the collection first, then the ones worth their price."""
        cards = [c for c in self.options.values() if fits(c) and self.within_bracket(c)]
        spare = sorted((c for c in cards if c.pk in self.spare), key=self.worth, reverse=True)
        buy = sorted((c for c in cards if c.pk not in self.spare), key=lambda c: self.worth(c) - self._cost(c.pk), reverse=True)
        # A spare card that would do little isn't a fix just because it's free.
        best = max((self.worth(c) for c in cards), default=0)
        spare = [c for c in spare if self.worth(c) >= ENOUGH * best]
        mine = spare[:max(most - 2, most - len(buy))]
        return mine + buy[:most - len(mine)]

    def _swap(self, land_target):
        """Pick what comes in and what goes out, aiming for this many lands."""
        keep = set(self.deck.plan_keep)
        self.lands, self.land_target = self.mana["lands"], land_target
        self.deck_basics = {s.card.name: [s.card, s.quantity] for s in self.played if s.card.is_basic_land and str(s.card_id) not in keep}

        size = sum(s.quantity for s in self.played)
        open_slots = max(0, self.deck.format.deck_size - size)
        over = max(0, size - self.deck.format.deck_size) if self.deck.format.deck_size_exact else 0
        open_slots, over = self._land_steps(open_slots, over)
        spells = lambda: [c for c in self.options.values() if not is_land(c)]  # noqa: E731
        for _ in range(over):
            _, _, cut = self._best([None], self._cuttable())
            if cut is None:
                break
            self._take(None, cut)
        for _ in range(open_slots):
            _, add, _ = self._best(spells(), [None])
            if add is None:
                break
            self._take(add, None)
        most = MAX_REBUILD if self.chosen or self.new_commander or self.wanted or self.colors != self.identity else MAX_SWAPS
        if self.most_swaps is not None:
            most = max(0, self.most_swaps - sum(bool(s.add and s.cut) for s in self.swaps))
        for _ in range(most):
            gain, add, cut = self._best(self._worth_adding(), self._cuttable())
            if add is None or cut is None or gain < MIN_GAIN:
                break
            self._take(add, cut)
        self.swaps += [Swap(None, c, why_cut=[self._why_must(c)]) for c in self.must]

    def _pair_up(self):
        """Match like with like. The cards coming in and going out were each picked for the whole deck; which one
        stands across from which is only how they're shown: a land for a land, removal for removal, a creature for a
        creature, near the same mana value. What's left over is the deck gaining (or losing) lands."""
        both = [s for s in self.swaps if s.add and s.cut]
        missing = [s.cut for s in both if s.cut.pk not in self.roles]
        self.roles.update(card_roles(missing) if missing else {})
        jobs = {c.pk: [j for j in SHOWN if j in self.roles.get(c.pk, ())] for s in both for c in (s.add, s.cut)}

        def likeness(add, cut):
            if is_land(add) or is_land(cut):
                return 200 if is_land(add) and is_land(cut) else -200
            return (40 * bool(set(jobs[add.pk]) & set(jobs[cut.pk])) + 30 * (_kind(add) == _kind(cut))
                    - 4 * abs(float(add.mana_value - cut.mana_value)))

        ranked = sorted(((likeness(a.add, b.cut), -i, -j) for i, a in enumerate(both) for j, b in enumerate(both)), reverse=True)
        taken_in, taken_out, out = set(), set(), {}
        for _, i, j in ranked:
            if i not in taken_in and j not in taken_out:
                taken_in.add(i)
                taken_out.add(j)
                out[-i] = (both[-j].cut, both[-j].why_cut)
        for i, s in enumerate(both):
            s.cut, s.why_cut = out[i]
        for s in self.swaps:
            s.group, s.match = self._describe(s, jobs)
        self.swaps.sort(key=lambda s: GROUPS.index(s.group))

    def _describe(self, swap, jobs):
        add, cut = swap.add, swap.cut
        if not add or not cut:
            return ("add", "To add") if add else ("cut", "To take out")
        if is_land(add) or is_land(cut):
            return ("land", "Land for land") if is_land(add) and is_land(cut) else ("more", "Makes room for a land") if is_land(add) else ("fewer", "Takes a land's place")
        shared = [j for j in jobs[add.pk] if j in jobs[cut.pk]]
        if shared:
            return "same", f"{BY_KEY[shared[0]].label} for {BY_KEY[shared[0]].label.lower()}"
        return "same", f"{_kind(cut)} out, {_kind(add).lower()} in" if _kind(add) != _kind(cut) else f"{_kind(add)} for {_kind(add).lower()}"

    def _price_commander(self):
        self.commander_swap = None
        card = self.new_commander
        if not card:
            return
        swap = Swap(card, self.old_commanders[0] if self.old_commanders else None)
        if not self.deck.on_arena:
            pk = str(card.pk)
            owned = ownership.owned_counts(self.deck.owner, [pk]).get(pk, 0)
            use = ownership.usage(self.deck.owner, [pk]).get(pk)
            here = any(s.card_id == card.pk for s in self.real_slots)
            if owned and (here or owned > (use.used if use else 0)):
                swap.owned = "spare"
            else:
                swap.price = wishlists.cheapest([card.pk]).get(card.pk, Decimal(0))
                swap.owned = ", ".join(name for _, name, _ in use.decks) if owned and use else ""
        self.commander_swap = swap
        self.left -= swap.price

    def _note_combos(self):
        gone = {s.cut.pk for s in self.swaps if s.cut}
        for s in self.swaps:
            for f in self.near.get(s.add, []) if s.add else []:
                if not any(c.pk in gone for c in f.others):
                    s.why_add.append(f"completes a combo with {' and '.join(c.name for c in f.others)}")
                    break

    # ---------------------------------------------------------------- results

    def by_need(self, gaps):
        """The swaps in one list, the most important first: cards that have to go, then what fills the gaps (``gaps``
        are their keys and labels, the biggest first), then plain upgrades. ``fills`` names the gap a swap is for."""
        def rank(s):
            s.fills = ""
            if s.group in ("cut", "add") and not s.add:
                return -1
            jobs = self.roles.get(s.add.pk, ()) if s.add else ()
            for i, (key, label) in enumerate(gaps):
                lands = key == "lands" and s.group in ("more", "add") or key.startswith("color-") and key[6:] in produces(s.add, self.identity)
                if key in jobs or is_land(s.add) and lands:
                    s.fills = label
                    return i
            return len(gaps) + (s.group == "land")
        return sorted(self.swaps, key=rank)

    @property
    def spent(self):
        return sum((s.price for s in [*self.swaps, *([self.commander_swap] if self.commander_swap else [])]), Decimal(0))

    def even_basics(self, slots):
        """The same slots with the basic lands shared out again by what the finished list needs. While a deck is filled
        from nothing its lands are picked before its spells, so they can't know yet."""
        mine = {self.basics[c].pk: c for c in self.identity if c in self.basics}
        basics = sum(s.quantity for s in slots if s.card_id in mine and s.board == DeckSlot.Board.MAIN)
        rest = [s for s in slots if s.card_id not in mine or s.board != DeckSlot.Board.MAIN]
        if len(mine) < 2 or not basics:
            return slots
        colors = {r["color"]: r for r in mana_check(self.deck, rest, self.identity)["colors"]}
        have, share = {c: colors[c]["lands"] for c in mine.values()}, Counter()
        for _ in range(basics):
            color = min(have, key=lambda c: (have[c] + 1) / (colors[c]["need"] or 0.5))
            have[color] += 1
            share[color] += 1
        return rest + [DeckSlot(deck=self.deck, card=self.basics[c], board=DeckSlot.Board.MAIN, quantity=n) for c, n in share.items()]

    def slots_after(self):
        """The deck's cards once every swap is made, as unsaved slots."""
        left = Counter({s.card_id: s.quantity for s in self.slots if s.board == DeckSlot.Board.MAIN})
        cards = {s.card_id: s.card for s in self.slots}
        for s in self.swaps:
            if s.cut:
                left[s.cut.pk] -= 1
            if s.add:
                left[s.add.pk] += 1
                cards.setdefault(s.add.pk, s.add)
        rest = [DeckSlot(deck=self.deck, card=s.card, board=s.board, quantity=s.quantity, house_rule=s.house_rule)
                for s in self.slots if s.board != DeckSlot.Board.MAIN]
        allowed = {s.card_id for s in self.slots if s.house_rule}
        return rest + [DeckSlot(deck=self.deck, card=cards[pk], board=DeckSlot.Board.MAIN, quantity=n, house_rule=pk in allowed)
                       for pk, n in left.items() if n > 0]


def commander_ideas(deck, themes, cards, only=()):
    """Commanders for the themes: the ones their decks use most (EDHREC), and for a creature type the legends of that
    type in the deck's colors. Each says how many of ``cards`` (the deck's nonland cards) its colors allow.
    All of them, best first, those in exactly the deck's colors before the rest: they keep every card, however few decks
    EDHREC has for them. With ``only``, just commanders of exactly those colors, and the most played of them whatever the theme."""
    counts = defaultdict(dict)  # name: {theme: decks}
    for theme in themes:
        try:
            page = edhrec.fetch_tag(theme.slug)[0]
        except edhrec.LookupFailed:
            continue
        for heading, rows in edhrec.card_lists(page):
            if heading == "Top Commanders":
                for r in rows:
                    counts[r["name"].split(" // ")[0]][theme.name] = r["decks"] or 0
    now = {s.card_id for s in deck.slots.all() if s.board == DeckSlot.Board.COMMANDER}
    found = {c.pk: c for c in Card.objects.filter(ai._names_filter({n: {"name": n} for n in counts}))} if counts else {}
    colors = sorted(set().union(*(c.color_identity for c in deck.commanders())))
    for theme in (t for t in themes if t.tribe):
        legends = Card.objects.filter(type_line__contains="Legendary").filter(type_line__contains=theme.tribe)
        found.update({c.pk: c for c in legends.filter(color_identity__contained_by=sorted(only) or colors)})
    if only:
        legends = Card.objects.filter(type_line__contains="Legendary", color_identity__contained_by=sorted(only), color_identity__len=len(only))
        found.update({c.pk: c for c in legends.filter(edhrec_rank__isnull=False).order_by("edhrec_rank")[:COLOR_LEGENDS]})
        found = {pk: c for pk, c in found.items() if set(c.color_identity) == set(only)}
    ideas = [c for c in found.values() if c.can_be_commander and c.pk not in now and c.legality(deck.format.legality_key) == "legal"
             and (not deck.on_arena or c.arena_rarity)]
    owned = {} if deck.on_arena else ownership.owned_counts(deck.owner, [str(c.pk) for c in ideas])
    used = {} if deck.on_arena else ownership.usage(deck.owner, list(owned))
    here = {s.card_id for s in deck.slots.all()}
    free = {pk for pk, n in owned.items() if n > (used[pk].used if pk in used else 0)} | {str(c.pk) for c in ideas if c.pk in here and str(c.pk) in owned}
    price = {} if deck.on_arena else wishlists.cheapest([c.pk for c in ideas])
    wished = set(WishItem.objects.filter(wishlist__deck=deck).values_list("card_id", flat=True))
    rows = []
    for c in ideas:
        fits = sum(set(x.color_identity) <= set(c.color_identity) for x in cards)
        rows.append({"card": c, "fits": fits, "of": len(cards), "decks": counts.get(c.name.split(" // ")[0], {}),
                     "price": price.get(c.pk), "owned": str(c.pk) in free,
                     "same": sorted(c.color_identity) == colors, "wished": c.pk in wished})
    # Best is well played with these themes while keeping most of the deck. Owned and wished for are only marked.
    rows.sort(key=lambda r: (not r["same"], -(sum(r["decks"].values()) + 50) * max(1, len(r["decks"])) ** 2 * (r["fits"] / max(1, r["of"])) ** 3, r["card"].edhrec_rank or 99999))
    prefetch_related_objects([r["card"] for r in rows], "default_printing")
    return rows


def _change_commander(deck, card):
    deck.slots.filter(board=DeckSlot.Board.COMMANDER).delete()
    main = deck.slots.filter(board=DeckSlot.Board.MAIN, card=card).first()
    if main:
        main.board = DeckSlot.Board.COMMANDER
        main.quantity = 1
        main.save(update_fields=["board", "quantity"])
    else:
        DeckSlot.objects.create(deck=deck, card=card, board=DeckSlot.Board.COMMANDER)


def apply(deck, pairs, commander=None, label="Before the upgrade plan"):
    """Make swaps in the deck: ``pairs`` is [(cut card id or None, add card id or None)], ``commander`` a card to
    lead it instead. The old list stays in History."""
    with binder_ops.filing(deck):
        return _apply(deck, pairs, commander, label)


def _apply(deck, pairs, commander, label):
    history.snapshot(deck, label)
    if commander:
        _change_commander(deck, commander)
    slots = {s.card_id: s for s in deck.slots.filter(board=DeckSlot.Board.MAIN)}
    elsewhere = set(deck.slots.exclude(board=DeckSlot.Board.MAIN).values_list("card_id", flat=True))
    cards = Card.objects.in_bulk([a for _, a in pairs if a])
    added = cut = 0
    for out, into in pairs:
        slot = slots.get(out)
        card = cards.get(into)
        if out and slot is None:  # already gone: leave this swap alone
            continue
        if card and not card.is_basic_land and (card.pk in slots or card.pk in elsewhere):
            continue
        if slot:
            if slot.quantity > 1:
                slot.quantity -= 1
                slot.save(update_fields=["quantity"])
            else:
                slot.delete()
                del slots[out]
            cut += 1
        if card:
            if card.pk in slots:
                slots[card.pk].quantity += 1
                slots[card.pk].save(update_fields=["quantity"])
            else:
                slots[card.pk] = DeckSlot.objects.create(deck=deck, card=card, board=DeckSlot.Board.MAIN)
            DeckSlot.all_objects.filter(deck=deck, card=card, board=DeckSlot.Board.MAYBE).delete()
            added += 1
    return added, cut
