"""Popular cards: what other players run with a deck's commander, or in decks of its themes (EDHREC)."""

from datetime import datetime

from django.db.models import Q
from django.shortcuts import render

from cards.models import Card

from . import edhrec, ownership, themes, wishlists
from .deck_views import _get_deck, deck_reasons
from .swap_views import judge

SHOW = [("missing", "Not in the deck"), ("owned", "I own"), ("all", "Everything")]
VIEWS = [("list", "List"), ("grid", "Images"), ("compact", "Compact")]
SORTS = {
    "best": ("Best for this deck", None),
    "share": ("Most played", lambda r: -(r["share"] or 0)),
    "synergy": ("Most typical of these decks", lambda r: -r["synergy"]),
    "price": ("Cheapest", lambda r: (r["price"] is None, r["price"] or 0)),
    "mana": ("Mana value", lambda r: r["card"].mana_value),
    "name": ("Name", lambda r: r["card"].name),
}


def _rows(data):
    """One row for each card on an EDHREC page, which lists some under more than one heading, and those headings."""
    rows, kinds = {}, []
    for heading, found in edhrec.card_lists(data):
        if "Commanders" in heading:
            continue
        kinds.append(heading)
        for r in found:
            rows.setdefault(r["name"].split(" // ")[0], {**r, "kinds": set()})["kinds"].add(heading)
    cards = {}
    for card in Card.objects.filter(Q(name__in=[r["name"] for r in rows.values()]) | Q(name__in=list(rows))).select_related("default_printing"):
        cards.setdefault(card.name.split(" // ")[0], card)
    return [{**r, "card": cards[front]} for front, r in rows.items() if front in cards], kinds


def deck_popular(request, pk):
    deck = _get_deck(request, pk)
    commanders = deck.commanders()
    context = {"deck": deck, "commanders": commanders}
    if not commanders:
        return render(request, "decks/popular.html", context)
    # Decks of the themes chosen for this deck come first: they say more about it than its commander does.
    chosen = {t.slug: t for t in themes.find_all(deck.plan_theme)[0]}
    sources = [*((slug, f"{t.name} decks") for slug, t in chosen.items()), ("commander", f"{' + '.join(c.name for c in commanders)} decks")]
    pick = request.GET.get
    source = pick("from") if pick("from") in dict(sources) else sources[0][0]
    context |= {"sources": sources, "source": source, "source_name": dict(sources)[source]}
    refresh = pick("refresh") == "1"
    try:
        data, fetched = edhrec.fetch([c.name for c in commanders], refresh=refresh) if source == "commander" else edhrec.fetch_tag(source, refresh=refresh)
    except edhrec.LookupFailed:
        context["error"] = "Couldn't reach EDHREC. This page needs the internet the first time for each commander or theme."
        return render(request, "decks/popular.html", context)

    rows, kinds = _rows(data)
    identity, key = set().union(*(c.color_identity for c in commanders)), deck.format.legality_key
    rows = [r for r in rows if set(r["card"].color_identity) <= identity and r["card"].legality(key) != "banned" and (not deck.on_arena or r["card"].arena_rarity)]
    ids = [r["card"].pk for r in rows]
    owned, price = ownership.owned_counts(request.user, [str(i) for i in ids]), wishlists.cheapest(ids)
    in_deck = set(deck.slots.values_list("card_id", flat=True))
    for r in rows:
        r.update(owned=owned.get(str(r["card"].pk), 0), price=price.get(r["card"].pk), in_deck=r["card"].pk in in_deck)
    groups = {"missing": [r for r in rows if not r["in_deck"]], "owned": [r for r in rows if r["owned"] and not r["in_deck"]], "all": rows}
    show = pick("show") if pick("show") in groups else "missing"
    kind = pick("kind") if pick("kind") in kinds else ""
    sort = pick("sort") if pick("sort") in SORTS else "best"
    if sort == "best":  # the upgrade plan's judgment: how well a card fits this deck and which gaps it fills
        plan = judge(deck)
        rank = lambda r: -plan.worth(r["card"])  # noqa: E731
    else:
        rank = SORTS[sort][1]
    # The look picked last is kept.
    view = next((v for v in (pick("view"), request.session.get("popular_view")) if v in dict(VIEWS)), "list")
    if pick("view") == view:
        request.session["popular_view"] = view
    shown = sorted((r for r in groups[show] if not kind or kind in r["kinds"]), key=lambda r: (rank(r), -(r["share"] or 0), r["card"].name))
    reasons = deck_reasons(deck, [r["card"] for r in shown if not r["in_deck"]])
    for r in shown:
        r["why"] = [] if r["in_deck"] else reasons.why(r["card"], r["synergy"])

    def link(**change):
        now = request.GET.copy()
        now.pop("refresh", None)
        for k, v in change.items():
            now[k] = v
        return "?" + now.urlencode()

    return render(request, "decks/popular.html", context | {
        "rows": shown, "show": show, "kind": kind, "sort": sort, "kinds": [(k, sum(k in r["kinds"] for r in groups[show])) for k in kinds],
        "sorts": [(k, label) for k, (label, _) in SORTS.items()], "tabs": [(k, label, len(groups[k]), link(show=k)) for k, label in SHOW],
        "view": view, "views": [(k, label, link(view=k)) for k, label in VIEWS], "again": link(refresh=1),
        "fetched": datetime.fromtimestamp(fetched), "in_deck_count": len(rows) - len(groups["missing"]), "total": len(rows),
        "edhrec_url": f"https://edhrec.com/tags/{source}" if source != "commander" else "https://edhrec.com/commanders/" + edhrec.slug([c.name for c in commanders]),
    })
