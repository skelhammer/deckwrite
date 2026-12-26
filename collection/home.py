"""The home page: your decks and what each one needs, then what your collection is worth and anything waiting for you."""

from django.db.models import Sum
from django.shortcuts import render

from cards.models import Card
from cards.sync import running_sync

from . import ownership, prices, values
from .deck_views import deck_card
from .models import Deck, ImportBatch, OwnedCopy

DECKS_SHOWN = 12  # each is graded on every visit


def unfinished_import(owner):
    """The latest upload, if it was never applied or cancelled."""
    batch = ImportBatch.objects.filter(owner=owner).order_by("-pk").first()
    return batch if batch and batch.status == ImportBatch.Status.PENDING else None


def home(request):
    owner = request.user
    decks = Deck.objects.filter(owner=owner)
    points = values.series(owner)
    return render(request, "home.html", {
        "card_count": Card.objects.count(),
        "running": running_sync(),
        "decks": [deck_card(d) for d in decks.select_related("format").order_by("-updated_at")[:DECKS_SHOWN]],
        "deck_count": decks.count(),
        "owned_count": OwnedCopy.objects.filter(owner=owner).aggregate(n=Sum("quantity"))["n"] or 0,
        "worth": points[-1] if points else None,
        "chart": values.chart(points),
        "change": values.change(points),
        "short": ownership.overcommitted(owner),
        "alerts": prices.alerts(owner),
        "pending": unfinished_import(owner),
    })
