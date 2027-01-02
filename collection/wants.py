"""What a player can ask the Plan page for more of, or to leave out: Scryfall's card tags, the useful ones in plain words."""

from django.db.models import Count

from cards.models import OracleTag

from .roles import tags_under

MOST = 5  # of each
USUAL = 40  # a tag on fewer cards isn't in the suggestions, though it can be typed in
NAMED = {
    "Ramp": ("ramp", "mana-rock", "mana-dork", "land-ramp"), "Card draw": ("card-advantage",), "Removal": ("spot-removal",),
    "Board wipes": ("sweeper",), "Protection": ("protection",), "Tutors": ("tutor",), "Counterspells": ("counterspell",),
    "Tokens": ("repeatable-creature-tokens", "multiple-bodies"), "Treasure": ("repeatable-treasures",),
    "Sacrifice": ("sacrifice-outlet-creature", "sacrifice-outlet-artifact"), "Death triggers": ("death-trigger", "death-trigger-self"),
    "Life drain": ("drain-life",), "Lifegain": ("lifegain", "repeatable-lifegain"), "+1/+1 counters": ("gives-p1-p1-counters", "p1-p1-counters-matter"),
    "Team pump": ("anthem", "power-boost-to-all"), "Graveyard": ("reanimate-creature", "regrowth-creature", "cards-in-graveyard-matter"),
    "Mill": ("mill-opponent", "mill-any"), "Discard": ("discard",), "Burn": ("burn-player", "burn-any"), "Attack triggers": ("attack-trigger", "attacking-matters"),
    "Extra turns": ("extra-turn",), "Extra combats": ("extra-combat-phase",), "Stealing": ("theft-creature", "theft-cast"), "Copying": ("copy-creature",),
    "Haste": ("gives-haste",), "Unblockable": ("gives-unblockable", "unblockable"), "Landfall": ("landfall",), "Blink": ("flicker-creature", "flicker-permanent"),
    "Artifacts": ("synergy-artifact",), "Equipment": ("synergy-equipment",), "Instants and sorceries": ("synergy-instant", "synergy-sorcery"),
    "Graveyard hate": ("hate-graveyard",), "Group hug": ("group-hug",), "Mana rocks": ("mana-rock",),
}
CHIPS = ["Ramp", "Card draw", "Removal", "Board wipes", "Protection", "Tokens", "Sacrifice", "Life drain", "Lifegain",
         "+1/+1 counters", "Team pump", "Graveyard", "Haste", "Treasure"]  # one click each on the page
_BY_KEY = {name.lower(): name for name in NAMED}


def _plain(slug):
    return slug.replace("-", " ")


def find_all(text):
    """(the names in a list with commas, as the page shows them; the ones that aren't a tag)."""
    found, unknown = [], []
    for part in (text or "").split(","):
        key = " ".join(part.lower().split())
        if not key:
            continue
        name = _BY_KEY.get(key) or (key if OracleTag.objects.filter(slug=key.replace(" ", "-")).exists() else "")
        if not name:
            unknown.append(part.strip())
        elif name not in found:
            found.append(name)
    return found, unknown


def tag_ids(names):
    """{name: ids of its tags and everything below them}."""
    return {name: tags_under(NAMED.get(name) or (name.replace(" ", "-"),)) for name in names}


def all_names():
    """Every name for the suggestions list: the plain ones, then Scryfall's other tags that are on enough cards."""
    from .planner import NOT_THEMES

    used = {slug for slugs in NAMED.values() for slug in slugs}
    rest = OracleTag.objects.exclude(slug__in=used | NOT_THEMES).annotate(n=Count("cardtag")).filter(n__gte=USUAL).order_by("slug")
    return [*NAMED, *(_plain(slug) for slug in rest.values_list("slug", flat=True) if _plain(slug) not in _BY_KEY)]
