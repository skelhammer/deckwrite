"""What Card Kingdom and Mana Pool ask for each printing, next to the TCGplayer price Scryfall gives, and
what Card Kingdom pays for it.

Both stores publish their whole price list for anyone to use, keyed by Scryfall id. The lists are read as
streams at each card-data sync. A store that can't be reached keeps the prices it had.
"""

import logging
from collections import defaultdict
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .combos import read_entries
from .models import Printing, StorePrice
from .precons import download

log = logging.getLogger(__name__)

FEEDS = {
    "cardkingdom": "https://api.cardkingdom.com/api/v2/pricelist",
    "manapool": "https://manapool.com/api/v1/prices/singles",
}
SITES = {"cardkingdom": "https://www.cardkingdom.com/", "manapool": "https://manapool.com/"}
AGENT = "mtg-deck-app/1.0"
BATCH = 5000


def _price(value, cents=False):
    try:
        price = Decimal(str(value))
    except InvalidOperation:  # None, or not a number
        return None
    price = price / 100 if cents else price
    return price.quantize(Decimal("0.01")) if price.is_finite() and 0 < price < 10**7 else None


def _url(store, path):
    """The card's page, only on the store's own site."""
    path = path or ""
    url = path if path.startswith(SITES[store]) else "" if ":" in path or path.startswith("/") or not path else SITES[store] + path
    return url if len(url) <= 300 else ""


def _card_kingdom(rows):
    """(scryfall id, name, finish, price, url, cash) of what's in stock or wanted, near mint. Foils are entries of their own."""
    for r in rows:
        if r.get("qty_retail") or r.get("qty_buying"):
            foil = str(r.get("is_foil")).lower() == "true"
            finish = "etched" if foil and "etched" in (r.get("variation") or "").lower() else "foil" if foil else "nonfoil"
            yield (r.get("scryfall_id"), r.get("name"), finish, _price(r.get("price_retail")) if r.get("qty_retail") else None,
                   _url("cardkingdom", r.get("url")), _price(r.get("price_buy")) if r.get("qty_buying") else None)


def _mana_pool(rows):
    """The same from Mana Pool: the cheapest near mint copy anyone there sells."""
    for r in rows:
        for finish, key in (("nonfoil", "price_cents_nm"), ("foil", "price_cents_nm_foil"), ("etched", "price_cents_nm_etched")):
            yield r.get("scryfall_id"), r.get("name"), finish, _price(r.get(key), cents=True), _url("manapool", r.get("url")), None


READERS = {"cardkingdom": _card_kingdom, "manapool": _mana_pool}


def import_prices(store, path):
    """Replace a store's prices with the ones in its file. Returns how many printings it sells."""
    paper = {str(pk) for pk in Printing.objects.filter(digital=False).values_list("pk", flat=True)}
    found, paid, names = defaultdict(dict), defaultdict(dict), defaultdict(set)
    for pk, name, finish, price, url, cash in READERS[store](read_entries(path, "data")):
        if pk not in paper:
            continue
        names[pk].add(name)
        if price is not None and (finish not in found[pk] or price < found[pk][finish][0]):
            found[pk][finish] = price, url
        if cash is not None and (finish not in paid[pk] or cash < paid[pk][finish][0]):  # two entries: don't promise the better one
            paid[pk][finish] = cash, url
    now, rows = timezone.now(), []
    for pk in names:
        by, pays = found[pk], paid[pk]
        if not (by or pays) or len(names[pk]) > 1:  # two different cards under one id: the store mixed them up
            continue
        price, foil, etched = (by.get(f, (None, "")) for f in ("nonfoil", "foil", "etched"))
        rows.append(StorePrice(printing_id=pk, store=store, price=price[0], price_foil=foil[0], price_etched=etched[0],
                               url=price[1] or foil[1] or etched[1] or next((u for _, u in pays.values()), ""),
                               url_foil=foil[1] or etched[1] or next((pays[f][1] for f in ("foil", "etched") if f in pays), ""),
                               **{k: pays[f][0] for k, f in (("cash", "nonfoil"), ("cash_foil", "foil"), ("cash_etched", "etched")) if f in pays},
                               as_of=now))
    if not rows:
        raise RuntimeError(f"No prices found in {store}'s list")
    with transaction.atomic():
        StorePrice.objects.filter(store=store).delete()
        StorePrice.objects.bulk_create(rows, batch_size=BATCH)
    return len(rows)


def sync_stores(progress=None):
    """Load every store's prices. Returns {store: printings}, without the ones that failed."""
    done = {}
    for store, url in FEEDS.items():
        label = StorePrice.Store(store).label
        if progress:
            progress(f"Updating {label} prices")
        path = settings.DATA_DIR / "stores" / f"{store}.json"
        try:
            done[store] = import_prices(store, download(path, url=url, agent=AGENT))
        except Exception as exc:  # yesterday's prices are better than none
            log.warning("%s prices not updated: %s", label, exc)
        finally:
            path.unlink(missing_ok=True)
    return done


def totals(items):
    """What a wish list costs at each store: [{label, total, missing}]. ``items`` have been through wishlists.priced."""
    if not items:
        return []
    finishes = {True: ("price_foil", "price_etched"), False: ("price",)}
    by_printing, by_card = defaultdict(dict), defaultdict(dict)
    rows = StorePrice.objects.filter(printing__card__in={i.card_id for i in items}).values(
        "store", "printing_id", "printing__card_id", "price", "price_foil", "price_etched")
    for r in rows:
        for foil, fields in finishes.items():
            price = min((r[f] for f in fields if r[f] is not None), default=None)
            if price is not None:
                by_printing[r["store"]][r["printing_id"], foil] = price
                key = r["printing__card_id"], foil
                by_card[r["store"]][key] = min(price, by_card[r["store"]].get(key, price))
    found = [{"label": "TCGplayer", "total": sum(i.total for i in items), "missing": sum(i.quantity for i in items if i.price is None)}]
    for store, label in StorePrice.Store.choices:
        if store not in by_card:
            continue
        total = missing = 0
        for i in items:
            price = by_printing[store].get((i.printing_id, i.foil)) if i.printing_id else by_card[store].get((i.card_id, i.foil))
            if price is None:
                missing += i.quantity
            else:
                total += price * i.quantity
        found.append({"label": label, "total": total, "missing": missing})
    return found if len(found) > 1 else []


def by_printing(printings):
    """Give each printing .stores: a row per store that has it, TCGplayer first, the lowest price of each finish marked."""
    sold = defaultdict(list)
    for s in StorePrice.objects.filter(printing__in=printings):
        sold[s.printing_id].append(s)
    for p in printings:
        foil = p.price_retail_foil if p.price_retail_foil is not None else p.price_retail_etched
        link = p.buy_links.get("tcgplayer", "")
        p.stores = [{"label": "TCGplayer", "price": p.price_retail, "foil": foil, "url": link, "url_foil": link}]
        for s in sorted(sold[p.pk], key=lambda s: s.store):
            if s.price is None and s.price_foil is None and s.price_etched is None:
                continue  # it only buys this one
            p.stores.append({"label": s.get_store_display(), "price": s.price, "url": s.url, "url_foil": s.url_foil or s.url,
                             "foil": s.price_foil if s.price_foil is not None else s.price_etched})
        for key in ("price", "foil"):
            have = [r for r in p.stores if r[key] is not None]
            if len(have) > 1:
                low = min(r[key] for r in have)
                for r in have:
                    r[f"best_{key}"] = r[key] == low
        p.cash = next(({"label": s.get_store_display(), "price": s.cash, "foil": s.cash_foil if s.cash_foil is not None else s.cash_etched}
                       for s in sold[p.pk] if (s.cash, s.cash_foil, s.cash_etched) != (None, None, None)), None)
