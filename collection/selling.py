"""The sell list: copies no deck plays and no wish list wants, with what Card Kingdom pays for them."""

from collections import defaultdict
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum

from cards.models import StorePrice

from .condition import worn
from .models import Deck, KeptCard, OwnedCopy, WishItem
from .ownership import usage
from .views import owned_copies

MINIMUMS = (("0.05", "Any price"), ("0.25", "25¢ and up"), ("1", "$1 and up"), ("5", "$5 and up"))


def _cash(store, copy):
    """What the store pays for this copy, or None. It only buys English cards, and not damaged ones."""
    if store is None or copy.language != "en" or copy.condition == "DMG":
        return None
    price = {"foil": store.cash_foil, "etched": store.cash_etched}.get(copy.finish, store.cash)
    return worn(price, copy.condition)


def sell_list(owner, extras=False, minimum=Decimal("0.05")):
    """Rows {copy, card, quantity, cash, total, worth, url}, the most cash first. ``extras`` keeps one of every card."""
    copies = list(owned_copies(owner).exclude(printing__card__type_line__startswith="Basic ").exclude(
        printing__card__in=KeptCard.objects.filter(owner=owner).values("card")))
    stores = {s.printing_id: s for s in StorePrice.objects.filter(
        store=StorePrice.Store.CARD_KINGDOM, printing__in={c.printing_id for c in copies})}
    used = {cid: u.used for cid, u in usage(owner).items()}
    wanted = dict(WishItem.objects.filter(wishlist__owner=owner).values_list("card").annotate(n=Sum("quantity")))
    boxes = set(Deck.objects.filter(owner=owner).exclude(source_binder="").values_list("source_binder", flat=True))
    by_card = defaultdict(list)
    for c in copies:
        by_card[c.printing.card_id].append(c)
    rows = []
    for card_id, mine in by_card.items():
        spare = sum(c.quantity for c in mine) - max(used.get(str(card_id), 0) + wanted.get(card_id, 0), 1 if extras else 0)
        cash = {c.pk: _cash(stores.get(c.printing_id), c) for c in mine}
        # A deck's own box is left alone as long as there's a copy elsewhere; then the best paid go first.
        for c in sorted(mine, key=lambda c: (c.location in boxes, -(cash[c.pk] or 0), c.pk)):
            n = min(spare, c.quantity)
            if n <= 0:
                break
            spare -= n
            if cash[c.pk] is not None and cash[c.pk] >= minimum:
                store = stores[c.printing_id]
                rows.append({"copy": c, "card": c.printing.card, "quantity": n, "cash": cash[c.pk], "total": cash[c.pk] * n,
                             "worth": c.unit_price, "url": store.url_foil if c.finish != "nonfoil" else store.url})
    rows.sort(key=lambda r: (-r["cash"], r["card"].name, r["copy"].pk))
    return rows


def totals(rows):
    return {"cards": sum(r["quantity"] for r in rows), "cash": sum((r["total"] for r in rows), Decimal(0)),
            "worth": sum(((r["worth"] or 0) * r["quantity"] for r in rows), Decimal(0))}


@transaction.atomic
def sold(copy, quantity):
    """Take sold copies out of the collection. Returns how many there were to take."""
    copy = OwnedCopy.objects.select_for_update().get(pk=copy.pk)
    n = max(1, min(quantity, copy.quantity))
    if n == copy.quantity:
        copy.delete()
    else:
        copy.quantity -= n
        copy.save(update_fields=["quantity", "updated_at"])
    return n
