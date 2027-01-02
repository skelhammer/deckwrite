"""Wish list screens."""

from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from cards import stores
from cards.models import Card, Printing

from . import binders as binder_ops
from . import decklist, wishlists
from .models import Deck, WishItem, WishList
from .params import MAX_COPIES, as_int, as_uuid, local_next


def _list(request, pk):
    return get_object_or_404(WishList, pk=pk, owner=request.user)


def wishlist_index(request):
    return render(request, "collection/wishlists.html", {"lists": wishlists.summaries(request.user)})


@require_POST
def wishlist_new(request):
    wl = wishlists.get_list(request.user, request.POST.get("name", ""))
    return redirect("collection:wishlist", pk=wl.pk)


def _list_context(request, wl):
    """What a list's cards and forms show. A deck that has no list yet has no cards on it."""
    if wl is None:
        return {"wl": None, "items": [], "count": 0, "total": 0}
    items = wishlists.priced(wl.items.select_related("card", "card__default_printing", "printing"), request.user)
    return {
        "wl": wl,
        "items": items,
        "count": sum(i.quantity for i in items),
        "total": sum(i.total for i in items),
        "stores": stores.totals(items),
        "binder_names": binder_ops.binder_names(request.user),
        "deck_places": binder_ops.deck_places(request.user),
    }


def wishlist_detail(request, pk):
    wl = _list(request, pk)
    if wl.deck_id:
        return redirect("decks:wishlist", pk=wl.deck_id)
    return render(request, "collection/wishlist.html", _list_context(request, wl))


def deck_wishlist(request, pk):
    """A deck's Wish list tab."""
    deck = get_object_or_404(Deck, pk=pk, owner=request.user)
    return render(request, "decks/wishlist.html", {"deck": deck, **_list_context(request, WishList.objects.filter(deck=deck).first())})


def heart_data(request):
    response = JsonResponse(wishlists.hearts(request.user))
    response["Cache-Control"] = "no-store"
    return response


@require_POST
def heart(request):
    """Put a card on a deck's wish list (or the general one), or take it off: the heart on a card's picture."""
    card = get_object_or_404(Card, pk=as_uuid(request.POST.get("card", "")))
    deck_id = as_int(request.POST.get("deck"))
    wl = wishlists.deck_list(get_object_or_404(Deck, pk=deck_id, owner=request.user)) if deck_id else wishlists.get_list(request.user, wishlists.GENERAL)
    on = request.POST.get("on") == "1"
    if not on:
        wl.items.filter(card=card).delete()
    elif not wl.items.filter(card=card).exists():
        wishlists.add(wl, card)
    return JsonResponse({"on": on, "message": f"{card.name} {'is on' if on else 'is off'} {wl.title}"})


def _card_from_post(request):
    card_id = request.POST.get("card", "")
    if card_id:
        if as_uuid(card_id):
            return Card.objects.filter(pk=card_id).first()
    name = request.POST.get("name", "").strip()
    if not name:
        return None
    item = decklist.match_decklist([decklist.ParsedLine(0, name, 1, name, "main")])[0]
    return Card.objects.filter(pk=item.card_id).first() if item.card_id else None


@require_POST
def wishlist_add(request, pk=None):
    """Add a card by name (a list page) or from a card page (which names the list)."""
    deck_id = as_int(request.POST.get("deck"))
    if deck_id:
        wl = wishlists.deck_list(get_object_or_404(Deck, pk=deck_id, owner=request.user))
    else:
        wl = _list(request, pk) if pk else wishlists.get_list(request.user, request.POST.get("list") or "Wish list")
    wl_url = reverse("collection:wishlist", args=[wl.pk])
    card = _card_from_post(request)
    if card is None:
        messages.error(request, "No card by that name.")
        return redirect(local_next(request) or wl_url)
    try:
        quantity = max(1, min(99, int(request.POST.get("quantity") or 1)))
    except ValueError:
        quantity = 1
    printing = None
    if request.POST.get("printing"):
        printing = Printing.objects.filter(pk=as_uuid(request.POST["printing"]), card=card).first()
    wishlists.add(wl, card, quantity, printing=printing, foil=bool(request.POST.get("foil")))
    messages.success(request, f"Added {quantity}× {card.name} to {wl.title}.")
    return redirect(local_next(request) or wl_url)


@require_POST
def wishitem_step(request, pk):
    item = get_object_or_404(WishItem, pk=pk, wishlist__owner=request.user)
    item.quantity = min(MAX_COPIES, item.quantity + as_int(request.POST.get("delta")))
    if item.quantity <= 0:
        item.delete()
        messages.success(request, f"Took {item.card.name} off {item.wishlist.title}.")
    else:
        item.save(update_fields=["quantity"])
    return redirect("collection:wishlist", pk=item.wishlist_id)


@require_POST
def wishitem_alert(request, pk):
    """Set (or clear, when blank) the price the item should drop to; it re-arms either way."""
    item = get_object_or_404(WishItem, pk=pk, wishlist__owner=request.user)
    text = request.POST.get("below", "").strip().lstrip("$").replace(",", "")
    try:
        below = Decimal(text) if text else None
        if below is not None and not (below.is_finite() and below < 1_000_000):
            raise InvalidOperation
    except InvalidOperation:
        messages.error(request, "Give the alert as a price, like 4.50.")
        return redirect("collection:wishlist", pk=item.wishlist_id)
    item.alert_below = below if below is None or below > 0 else None
    item.alert_hit_at = item.alert_price = None
    item.save(update_fields=["alert_below", "alert_hit_at", "alert_price"])
    if item.alert_below is not None:
        from .prices import check_alerts

        check_alerts()  # maybe it's already that cheap
    return redirect("collection:wishlist", pk=item.wishlist_id)


@require_POST
def wishitem_got(request, pk):
    item = get_object_or_404(WishItem.objects.select_related("card", "wishlist"), pk=pk, wishlist__owner=request.user)
    to = request.POST.get("to", "")
    wl_pk, name, n = item.wishlist_id, item.card.name, item.quantity
    try:
        location = binder_ops.clean_name(request.POST.get("to_new", "") if to == "__new__" else "" if to == "-" else to)
        wishlists.got_it(item, location)
    except binder_ops.BinderError as e:
        messages.error(request, str(e))
        return redirect("collection:wishlist", pk=wl_pk)
    messages.success(request, f"{n}× {name} moved into “{location or 'No binder'}”.")
    return redirect("collection:wishlist", pk=wl_pk)


@require_POST
def wishlist_rename(request, pk):
    wl = _list(request, pk)
    name = " ".join(request.POST.get("name", "").split())
    if len(name) > binder_ops.MAX_NAME:
        messages.error(request, f"Wish list names can be at most {binder_ops.MAX_NAME} characters.")
    elif name and not WishList.objects.filter(owner=request.user, name=name).exclude(pk=wl.pk).exists():
        wl.name = name
        wl.save(update_fields=["name"])
    else:
        messages.error(request, "Pick a name no other wish list has.")
    return redirect("collection:wishlist", pk=wl.pk)


@require_POST
def wishlist_delete(request, pk):
    wl = _list(request, pk)
    title, deck_id = wl.title, wl.deck_id
    wl.delete()
    if deck_id:  # the deck's tab stays, with nothing on it
        messages.success(request, f"Cleared {title}.")
        return redirect("decks:wishlist", pk=deck_id)
    messages.success(request, f"Deleted the wish list {title}.")
    return redirect("collection:wishlists")


@require_POST
def wishlist_from_deck(request, deck_pk):
    deck = get_object_or_404(Deck, pk=deck_pk, owner=request.user)
    wl, n = wishlists.from_deck(deck)
    if n:
        messages.success(request, f"{n} card{'s' if n != 1 else ''} this deck needs are on {wl.name}.")
    else:
        messages.info(request, "You own every card this deck uses, so its buy list is empty.")
    return redirect("collection:wishlist", pk=wl.pk)
