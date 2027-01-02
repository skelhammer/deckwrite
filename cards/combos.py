"""Combos: every combo Commander Spellbook knows, from its bulk file.

https://json.commanderspellbook.com/variants.json.gz is about 36 MB packed and 830 MB unpacked, so it is
read as a stream. It is downloaded to DATA_DIR (never committed) and loaded at most once a week. Decks are
matched against it here, on this computer: no decklist is sent anywhere.
"""

import gzip
import json
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from .models import Card, Combo, ComboCard
from .precons import download

FILE_URL = "https://json.commanderspellbook.com/variants.json.gz"
REFRESH_EVERY = timedelta(days=7)
BATCH = 5000
CHUNK = 1 << 22


def due():
    last = Combo.objects.aggregate(at=Max("loaded_at"))["at"]
    return last is None or last < timezone.now() - REFRESH_EVERY


def read_entries(path, key="variants"):
    """Yield each entry of the list under ``key`` in a JSON file without holding the whole file in memory."""
    decode = json.JSONDecoder().raw_decode
    with open(path, "rb") as probe:
        packed = probe.read(2) == b"\x1f\x8b"
    with (gzip.open if packed else open)(path, "rt", encoding="utf-8") as f:
        text = f.read(CHUNK)
        i = text.index("[", text.index(f'"{key}"')) + 1
        while True:
            while i < len(text) and text[i] in " ,\n\r\t":
                i += 1
            if i < len(text) and text[i] == "]":
                return
            try:
                entry, i = decode(text, i)
            except ValueError:  # cut off mid-entry: read on
                more = f.read(CHUNK)
                if not more:
                    raise RuntimeError("The file ends too early")
                text, i = text[i:] + more, 0
                continue
            yield entry


def read_combo(v, known):
    """(Combo, [ComboCard]) for one entry, or None if it isn't usable here."""
    if v.get("status") != "OK" or v.get("spoiler"):
        return None
    cards = {}
    for use in v.get("uses") or []:
        card_id = use["card"].get("oracleId")
        if card_id not in known:
            return None
        cards[card_id] = cards.get(card_id, False) or bool(use.get("mustBeCommander"))
    if not cards:
        return None
    combo = Combo(
        id=v["id"][:250], size=len(cards), identity=[c for c in v.get("identity") or "" if c in "WUBRG"],
        produces=[p["feature"]["name"][:300] for p in v.get("produces") or []],
        needs=[r["template"]["name"][:300] for r in v.get("requires") or []],
        prerequisites="\n".join(t for t in (v.get("easyPrerequisites"), v.get("notablePrerequisites")) if t),
        mana_needed=(v.get("manaNeeded") or "")[:300], description=v.get("description") or "", popularity=v.get("popularity") or 0,
    )
    return combo, [ComboCard(combo_id=combo.id, card_id=c, must_be_commander=m) for c, m in cards.items()]


def import_combos(path, progress=None):
    """Replace every combo with the file's. Returns the count."""
    known = {str(c) for c in Card.objects.values_list("pk", flat=True)}
    combos, links, count = [], [], 0

    def flush():
        Combo.objects.bulk_create(combos)
        ComboCard.objects.bulk_create(links, batch_size=BATCH)
        combos.clear()
        links.clear()

    with transaction.atomic():
        ComboCard.objects.all()._raw_delete(ComboCard.objects.db)
        Combo.objects.all()._raw_delete(Combo.objects.db)
        for v in read_entries(path):
            found = read_combo(v, known)
            if not found:
                continue
            combos.append(found[0])
            links.extend(found[1])
            count += 1
            if len(combos) >= BATCH:
                flush()
                if progress:
                    progress(f"Loading combos: {count:,}")
        flush()
        if not count:
            raise RuntimeError("No combos found in the file")
    return count


def sync_combos(progress=None, force=False):
    """Download and load the combos if due (or forced). Returns the count loaded, or None if skipped."""
    if not force and not due():
        return None
    if progress:
        progress("Downloading combos")
    path = download(settings.DATA_DIR / "spellbook" / "variants.json.gz", url=FILE_URL, packed=True)
    try:
        return import_combos(path, progress)
    finally:
        path.unlink(missing_ok=True)
