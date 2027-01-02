import json
import tempfile
from decimal import Decimal as D
from pathlib import Path
from unittest import mock

from django.urls import reverse

from cards import stores
from cards.models import StorePrice
from collection import wishlists
from collection.tests.test_decks import DeckTestBase


def ck(pk, price, foil="false", name="Test Bolt", variation="", qty=3, url="mtg/x/test-bolt"):
    return {"scryfall_id": str(pk), "name": name, "variation": variation, "is_foil": foil, "price_retail": price, "qty_retail": qty, "url": url}


class StoreTests(DeckTestBase):
    def load(self, store, rows):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "list.json"
            path.write_text(json.dumps({"meta": {"base_url": "x"}, "data": rows}), encoding="utf-8")
            return stores.import_prices(store, path)

    def setUp(self):
        super().setUp()
        self.p = self.bolt.default_printing

    def test_card_kingdom(self):
        n = self.load("cardkingdom", [
            ck(self.p.pk, "2.50"), ck(self.p.pk, "1.99"), ck(self.p.pk, "9.00", "true", url="mtg/x/test-bolt-foil"),
            ck(self.p.pk, "0.10", qty=0), ck("00000000-0000-0000-0000-000000000000", "1.00")])
        s = StorePrice.objects.get()
        self.assertEqual((n, s.price, s.price_foil, s.price_etched), (1, D("1.99"), D("9.00"), None))  # sold out doesn't count
        self.assertEqual((s.url, s.url_foil), ("https://www.cardkingdom.com/mtg/x/test-bolt", "https://www.cardkingdom.com/mtg/x/test-bolt-foil"))

    def test_mana_pool_replaces_its_own_prices_only(self):
        self.load("cardkingdom", [ck(self.p.pk, "2.50")])
        row = {"scryfall_id": str(self.p.pk), "name": "Test Bolt", "price_cents_nm": 205, "price_cents_nm_etched": 1426, "url": "https://evil.example/x"}
        self.load("manapool", [{**row, "price_cents_nm": 999}])
        self.load("manapool", [row])
        s = StorePrice.objects.get(store="manapool")
        self.assertEqual((s.price, s.price_foil, s.price_etched, s.url), (D("2.05"), None, D("14.26"), ""))
        self.assertEqual(StorePrice.objects.count(), 2)

    def test_mixed_up_ids_and_empty_lists_are_refused(self):
        self.load("cardkingdom", [ck(self.p.pk, "2.50")])
        with self.assertRaises(RuntimeError):
            self.load("cardkingdom", [ck(self.p.pk, "1.00"), ck(self.p.pk, "4.00", name="Drain Life")])
        self.assertEqual(StorePrice.objects.get().price, D("2.50"))

    def test_a_store_that_is_down_keeps_its_prices(self):
        self.load("cardkingdom", [ck(self.p.pk, "2.50")])
        with mock.patch("cards.stores.download", side_effect=OSError("down")), self.assertLogs("cards.stores", "WARNING"):
            self.assertEqual(stores.sync_stores(), {})
        self.assertEqual(StorePrice.objects.count(), 1)

    def test_card_page_and_wish_list(self):
        self.p.price_retail, self.p.price_retail_foil = D("3.00"), D("8.00")
        self.p.save()
        self.load("cardkingdom", [ck(self.p.pk, "2.50")])
        page = self.client.get(reverse("cards:detail", args=[self.bolt.pk]))
        self.assertContains(page, "Card Kingdom")
        self.assertContains(page, 'class="best"><a href="https://www.cardkingdom.com/mtg/x/test-bolt"')
        wl = wishlists.get_list(self.user, "Wants")
        wishlists.add(wl, self.bolt, 2)
        wishlists.add(wl, self.bolt, 1, foil=True)
        found = {s["label"]: s for s in self.client.get(reverse("collection:wishlist", args=[wl.pk])).context["stores"]}
        self.assertEqual((found["Card Kingdom"]["total"], found["Card Kingdom"]["missing"]), (D("5.00"), 1))
        self.assertEqual(found["TCGplayer"]["total"], D("10.50"))  # two at the cheapest 1.25, and a foil at the foil price
        self.assertEqual(set(found), {"TCGplayer", "Card Kingdom"})
