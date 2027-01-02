"""The Sell list tab."""

from decimal import Decimal
from urllib.parse import urlencode

from django.contrib import messages
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from cards.models import Card, StorePrice

from . import selling
from .export import CONDITIONS, FINISHES, _csv_response
from .models import KeptCard, OwnedCopy
from .params import as_int, local_next

PER_PAGE = 100


def _options(request):
    minimum = request.GET.get("min", "")
    minimum = minimum if minimum in dict(selling.MINIMUMS) else "0.25"
    return {"extras": request.GET.get("show") == "extras", "minimum": Decimal(minimum)}, minimum


def sell_list(request):
    options, minimum = _options(request)
    rows = selling.sell_list(request.user, **options)
    show = "extras" if options["extras"] else "spare"
    store = StorePrice.objects.filter(store=StorePrice.Store.CARD_KINGDOM)
    return render(request, "collection/selling.html", {
        "page": Paginator(rows, PER_PAGE).get_page(request.GET.get("page")),
        "totals": selling.totals(rows), "show": show, "minimum": minimum, "minimums": selling.MINIMUMS,
        "query": urlencode({"show": show, "min": minimum}),
        "kept": KeptCard.objects.filter(owner=request.user).select_related("card").order_by("card__name"),
        "priced": store.exclude(cash=None, cash_foil=None, cash_etched=None).exists(),
        "as_of": store.values_list("as_of", flat=True).first(),
    })


def export_sell_list(request):
    options, _ = _options(request)
    rows = ([r["card"].name, r["copy"].printing.set_code.upper(), r["copy"].printing.set_name, r["copy"].printing.collector_number,
             FINISHES.get(r["copy"].finish, "normal"), CONDITIONS.get(r["copy"].condition, "near_mint"), r["copy"].language,
             r["copy"].location, r["quantity"], r["cash"], r["total"], r["worth"], str(r["copy"].printing_id)]
            for r in selling.sell_list(request.user, **options))
    return _csv_response(f"sell-list-{timezone.localdate()}", [
        "Name", "Set code", "Set name", "Collector number", "Foil", "Condition", "Language", "Binder", "Quantity",
        "Card Kingdom pays", "Total", "TCGplayer market", "Scryfall ID"], rows)


def _back(request):
    return redirect(local_next(request) or reverse("collection:selling"))


@require_POST
def keep(request, oracle_id):
    """Never offer this card for sale, or offer it again."""
    card = get_object_or_404(Card, pk=oracle_id)
    if request.POST.get("keep") == "0":
        KeptCard.objects.filter(owner=request.user, card=card).delete()
        messages.success(request, f"{card.name} can be on the sell list again.")
    else:
        KeptCard.objects.get_or_create(owner=request.user, card=card)
        messages.success(request, f"Keeping {card.name}.")
    return _back(request)


@require_POST
def sold(request, pk):
    copy = get_object_or_404(OwnedCopy.objects.select_related("printing__card"), pk=pk, owner=request.user)
    name = copy.printing.card.name
    n = selling.sold(copy, as_int(request.POST.get("quantity")) or 1)
    messages.success(request, f"Sold {n} {name}. {'It is' if n == 1 else 'They are'} out of your collection.")
    return _back(request)
