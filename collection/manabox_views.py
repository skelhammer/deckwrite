"""The Update ManaBox page: one file per binder to import there, and what to take out by hand."""

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils.text import slugify
from django.views.decorators.http import require_POST

from cards.models import Printing

from . import manabox
from .export import COLLECTION_HEADERS, CONDITIONS, FINISHES, _csv_response


def _file(name, items):
    """A file of one binder's cards. It names no binder: ManaBox asks which one they go in."""
    printings = Printing.objects.select_related("card").in_bulk([key[0] for key, _ in items])
    printings = {str(pk): p for pk, p in printings.items()}
    rows = []
    for (pid, condition, finish, language, _binder), n in items:
        if p := printings.get(pid):
            rows.append([p.card.name, p.set_code.upper(), p.set_name, p.collector_number, FINISHES.get(finish, "normal"),
                         p.rarity, n, pid, CONDITIONS.get(condition, "near_mint"), language])
    return _csv_response(name, COLLECTION_HEADERS[2:], sorted(rows))


def to_manabox(request):
    state = manabox.get(request.user)
    if state is None:
        return render(request, "collection/to_manabox.html", {"state": None})
    changes = manabox.outgoing(state)
    printings = Printing.objects.select_related("card").in_bulk({key[0] for c in changes for key, _ in c.add + c.take})
    printings = {str(pk): p for pk, p in printings.items()}
    goes_to = {}
    for c in changes:
        for key, _ in c.add:
            goes_to.setdefault(key[:4], c.name)
    decks = manabox.deck_names(request.user)

    def rows(items, moved):
        found = [{"printing": printings[key[0]], "finish": key[2], "n": n, "to": goes_to.get(key[:4]) if moved else None}
                 for key, n in items if key[0] in printings]
        return sorted(found, key=lambda r: r["printing"].card.name)

    for c in changes:
        c.add_rows, c.take_rows = rows(c.add, False), rows(c.take, True)
        c.deck = decks.get(c.place)
    return render(request, "collection/to_manabox.html", {"state": state, "changes": changes})


def _binder(request, data):
    state = manabox.get(request.user)
    name = data.get("binder", "")
    change = next((c for c in manabox.outgoing(state) if c.name == name), None) if state else None
    if change is None:
        raise Http404("ManaBox matches this binder already")
    return state, change


def to_manabox_file(request):
    """The cards to add to one binder, or with ``all`` everything it should hold."""
    state, change = _binder(request, request.GET)
    everything = bool(request.GET.get("all"))
    items = manabox.binder_now(state, change.name) if everything else change.add
    return _file(f"manabox-{slugify(change.name) or 'binder'}{'-whole' if everything else ''}", items)


@require_POST
def to_manabox_done(request):
    state, change = _binder(request, request.POST)
    manabox.mark_done(state, change.name)
    messages.success(request, f"{change.name} is up to date in ManaBox.")
    return redirect("collection:to_manabox")
