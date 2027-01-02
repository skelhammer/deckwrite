"""Keeping ManaBox and this app the same, when cards change in both.

``ManaBoxState`` remembers what ManaBox had the last time the two met. An import compares three things:
what ManaBox had then, what it has now (the file), and what's here. Only what changed in ManaBox is
applied, so swaps and moves made here stay. The other way round, ``outgoing`` lists what changed here,
binder by binder: ManaBox's import adds one file's cards to one binder the player picks.

A count is keyed (printing id, condition, finish, language, binder). ``names`` maps a binder's name in
ManaBox to its place here, where they differ (a deck renamed here).
"""

from collections import Counter, defaultdict
from dataclasses import dataclass, field

from . import importing
from .models import Deck, ImportBatch, ManaBoxState, OwnedCopy

SAME = 0.6  # a binder ManaBox calls something else is this one when this share of the cards match
NO_BINDER = "No binder"  # ManaBox needs a name for the cards filed nowhere here


def here_counts(owner):
    counts = Counter()
    for c in OwnedCopy.objects.filter(owner=owner):
        counts[importing._key_of(c)] += c.quantity
    return counts


def file_counts(rows, fixups=None):
    """What the file says you own, under ManaBox's own binder names."""
    counts = Counter()
    for r in rows:
        printing_id = r.printing_id or (fixups or {}).get(r.line, "")
        if r.owned and not r.proxy and printing_id:
            counts[(printing_id, r.condition, r.finish, r.language, r.binder)] += r.quantity
    return counts


def counts_of(state):
    counts = Counter()
    for *key, quantity in state.cards:
        counts[tuple(key)] += quantity
    return counts


def _store(state, counts):
    state.cards = [[*key, n] for key, n in sorted(counts.items()) if n > 0]


def is_from_manabox(rows, has_binders):
    """ManaBox's own files name the binder and date every scan; this app's export has no dates."""
    return bool(has_binders and importing.newest_scan(rows))


def get(owner):
    """The owner's state, or one made from their last ManaBox import (not saved), or None."""
    state = ManaBoxState.objects.filter(owner=owner).first()
    if state is None:
        last = ImportBatch.objects.filter(owner=owner, status=ImportBatch.Status.APPLIED, has_binders=True,
                                          scanned_through__isnull=False).order_by("-applied_at").first()
        if last is None:
            return None
        state = ManaBoxState(owner=owner)
        _store(state, file_counts(importing.rows_from_json(last.rows)))
        state.names = {b: d.source_binder for b, d in importing.remembered_targets(last).items() if d.source_binder}
    _spot_renames(state)
    return state


def _spot_renames(state):
    """Binders renamed here before names were kept: same cards, another name."""
    there, here = defaultdict(Counter), defaultdict(Counter)
    for key, n in counts_of(state).items():
        there[key[4]][key[:4]] += n
    for key, n in here_counts(state.owner).items():
        here[key[4]][key[:4]] += n
    lost = [b for b in there if b and b not in here and b not in state.names]
    taken = {state.names.get(b, b) for b in there}
    spare = [p for p in here if p and p not in taken]
    for binder in lost:
        best = max(spare, key=lambda p: (here[p] & there[binder]).total(), default=None)
        if best and (here[best] & there[binder]).total() >= SAME * max(here[best].total(), there[binder].total()):
            state.names[binder] = best
            spare.remove(best)


def renamed(owner, old, new):
    """A binder or deck got another name here: ManaBox still uses the old one."""
    state = get(owner)
    if state is None:
        return
    for binder in {key[4] for key in counts_of(state)}:
        if state.names.get(binder, binder) == old:
            state.names[binder] = new
    state.save()


# --------------------------------------------------------------------------- ManaBox to here


def _three_way(before, here, there):
    """One count after an import, from what ManaBox had before, what's here, and what ManaBox has now."""
    if there == before:
        return here
    if here == before:
        return there
    if min(here, there) > before:  # the same card added in both
        return max(here, there)
    if max(here, there) < before:
        return min(here, there)
    return max(0, here + there - before)


def merge(before, here, there, whole=True):
    """The collection after an import. All three use this app's places. ``whole``: the file is every binder."""
    result = Counter()
    for key in {*before, *here, *there}:
        result[key] = _three_way(before[key], here[key], there[key])
    if whole:
        # A card moved here and sold or moved in ManaBox would be counted twice, or never leave: check its total.
        groups = defaultdict(set)
        for key in result:
            groups[key[:4]].add(key)
        for keys in groups.values():
            if all(there[k] == before[k] for k in keys):
                continue
            total = _three_way(*(sum(counts[k] for k in keys) for counts in (before, here, there)))
            extra = sum(result[k] for k in keys) - total
            for over_file in (True, False):
                for k in sorted(keys):
                    take = min(extra, max(0, result[k] - there[k]) if over_file else result[k])
                    if take > 0:
                        result[k] -= take
                        extra -= take
    return Counter({k: n for k, n in result.items() if n > 0})


def record(owner, rows, fixups=None, names=None, whole=True):
    """After an import: this is what ManaBox has now. A file of some binders only says so for those."""
    state = get(owner) or ManaBoxState(owner=owner)
    new = file_counts(rows, fixups)
    if not whole:
        binders = {r.binder for r in rows}
        new.update({k: n for k, n in counts_of(state).items() if k[4] not in binders})
    _store(state, new)
    state.names.update({b: place for b, place in (names or {}).items() if b != place or b in state.names})
    ManaBoxState.objects.filter(owner=owner).exclude(pk=state.pk).delete()
    state.save()


# --------------------------------------------------------------------------- here to ManaBox


@dataclass
class BinderChanges:
    name: str  # what ManaBox calls it
    place: str  # what it's called here
    new: bool  # ManaBox doesn't have it yet
    add: list = field(default_factory=list)  # [(key, copies)]
    take: list = field(default_factory=list)

    @property
    def add_count(self):
        return sum(n for _, n in self.add)

    @property
    def take_count(self):
        return sum(n for _, n in self.take)


def _there_names(state, here, before):
    """{place here: its name in ManaBox}. A name ManaBox uses for another place gets a number."""
    known = {key[4] for key in before}
    found = {}
    for binder in sorted(known):
        found.setdefault(state.names.get(binder, binder), binder)
    for binder, place in state.names.items():  # a binder that was empty there last time
        found.setdefault(place, binder)
    used = set(found.values()) | known
    for place in sorted({key[4] for key in here}):
        if place in found:
            continue
        base = name = place or NO_BINDER
        n = 2
        while name in used:
            name, n = f"{base} ({n})", n + 1
        found[place] = name
        used.add(name)
        if name != place:
            state.names[name] = place
    return found


def outgoing(state):
    """[BinderChanges] for every ManaBox binder that no longer matches what's here."""
    before, here = counts_of(state), here_counts(state.owner)
    names = _there_names(state, here, before)
    now = Counter()
    for key, n in here.items():
        now[(*key[:4], names[key[4]])] += n
    known = {key[4] for key in before}
    changes = {}
    for key in {*before, *now}:
        diff = now[key] - before[key]
        if not diff:
            continue
        binder = key[4]
        if binder not in changes:
            changes[binder] = BinderChanges(binder, state.names.get(binder, binder), binder not in known)
        (changes[binder].add if diff > 0 else changes[binder].take).append((key, abs(diff)))
    return sorted(changes.values(), key=lambda c: c.name.lower())


def binder_now(state, binder):
    """Everything the binder should hold: [(key, copies)]."""
    here = here_counts(state.owner)
    names = _there_names(state, here, counts_of(state))
    return [(key, n) for key, n in here.items() if names[key[4]] == binder]


def mark_done(state, binder):
    """The player has made this binder's changes in ManaBox."""
    counts = Counter({k: n for k, n in counts_of(state).items() if k[4] != binder})
    for key, n in binder_now(state, binder):
        counts[(*key[:4], binder)] += n
    _store(state, counts)
    state.save()


def deck_names(owner):
    return {d.source_binder: d.name for d in Deck.objects.filter(owner=owner).exclude(source_binder="")}
