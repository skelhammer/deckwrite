"""TCGplayer's low, mid and market price of each printing, from TCGCSV's free daily copy of its price lists.

TCGCSV updates once a day and asks for one pass a day, a named client and a pause between requests. So
nothing is fetched until it has something newer than what we have, and pages here only read the database.
"""

import logging
import time
from collections import defaultdict
from datetime import datetime

import httpx
from django.db import transaction

from .models import Printing, TcgPrice
from .stores import AGENT, BATCH, _price

log = logging.getLogger(__name__)

ROOT = "https://tcgcsv.com"
MAGIC = f"{ROOT}/tcgplayer/1"
PAUSE = 0.12  # seconds between requests
MAX_FAILURES = 10  # then it's down: stop asking


def _products():
    """{TCGplayer product id: [(printing id, whether it's the etched product)]}"""
    found = defaultdict(list)
    for pk, plain, etched in Printing.objects.filter(digital=False).values_list("pk", "tcgplayer_id", "tcgplayer_etched_id"):
        if plain:
            found[plain].append((pk, False))
        if etched:
            found[etched].append((pk, True))
    return found


def _rows(entries, products, as_of):
    for e in entries:
        for pk, etched in products.get(e.get("productId"), ()):
            finish = "etched" if etched else {"Normal": "nonfoil", "Foil": "foil"}.get(e.get("subTypeName"))
            low, mid, market = (_price(e.get(k)) for k in ("lowPrice", "midPrice", "marketPrice"))
            if finish and (low or mid or market):
                yield (pk, finish), TcgPrice(printing_id=pk, finish=finish, low=low, mid=mid, market=market, as_of=as_of)


def sync_tcgplayer(progress=None, client=None, pause=PAUSE):
    """Load today's prices. Returns how many were saved, 0 when there's nothing newer or it can't be reached."""
    http = client or httpx.Client(headers={"User-Agent": AGENT}, timeout=30, follow_redirects=True)
    try:
        as_of = datetime.fromisoformat(http.get(f"{ROOT}/last-updated.txt").raise_for_status().text.strip())
        products = _products()
        if not products or TcgPrice.objects.filter(as_of__gte=as_of).exists():
            return 0
        groups = [g["groupId"] for g in http.get(f"{MAGIC}/groups").raise_for_status().json()["results"]]
        found, failed = {}, 0
        for n, group in enumerate(groups):
            if progress and n % 50 == 0:
                progress(f"Updating TCGplayer prices: set {n + 1} of {len(groups)}")
            time.sleep(pause)
            try:
                entries = http.get(f"{MAGIC}/{int(group)}/prices").raise_for_status().json()["results"]
            except (httpx.HTTPError, ValueError, KeyError) as exc:
                failed += 1
                log.warning("TCGplayer prices of group %s not loaded: %s", group, exc)
                if failed >= MAX_FAILURES:
                    raise RuntimeError("too many requests failed") from exc
                continue
            found.update(_rows(entries, products, as_of))
        if not found:
            raise RuntimeError("no prices found")
        with transaction.atomic():
            old = TcgPrice.objects.all()  # a set that failed keeps the prices it had
            (old.filter(printing__in={pk for pk, _ in found}) if failed else old).delete()
            TcgPrice.objects.bulk_create(found.values(), batch_size=BATCH)
        return len(found)
    except Exception as exc:  # yesterday's prices are better than none
        log.warning("TCGplayer prices not updated: %s", exc)
        return 0
    finally:
        if client is None:
            http.close()


def table(printing):
    """[{label, finish, low, mid, market}] of a printing, one row per finish it comes in."""
    if printing is None or printing.digital:
        return []
    have = {p.finish: p for p in printing.tcg_prices.all()}
    rows = []
    for finish, label in (("nonfoil", "Normal"), ("foil", "Foil"), ("etched", "Etched")):
        p = have.get(finish)
        market = (p and p.market) or {"nonfoil": printing.price_retail, "foil": printing.price_retail_foil, "etched": printing.price_retail_etched}[finish]
        if p or market is not None:
            rows.append({"label": label, "finish": finish, "low": p and p.low, "mid": p and p.mid, "market": market})
    return rows


def lowest(printings):
    """The least any of these printings goes for, in any finish: TCGplayer's low, or the market price where there's no
    low. A low under half the market price is left out: that's a wrecked copy or a teaser listing, not what it costs."""
    lows = {}
    for pk, low, market in TcgPrice.objects.filter(printing__in=printings, low__isnull=False).values_list("printing_id", "low", "market"):
        if market and low < market / 2:
            continue
        lows[pk] = min(low, lows.get(pk, low))
    prices = list(lows.values())
    for p in printings:
        if p.pk not in lows:
            prices += [x for x in (p.price_retail, p.price_retail_foil, p.price_retail_etched) if x is not None]
    return min(prices, default=None)
