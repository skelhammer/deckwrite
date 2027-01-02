import json
import tempfile
from decimal import Decimal as D
from pathlib import Path

import httpx
from django.urls import reverse
from django.utils import timezone

from cards import stores, tcgplayer
from cards.models import Printing, StorePrice, TcgPrice
from collection import selling, values, wishlists
from collection.condition import worn
from collection.models import KeptCard, OwnedCopy

from .test_decks import DeckTestBase


class SellTests(DeckTestBase):
    def setUp(self):
        super().setUp()
        for card, cash in ((self.bolt, "2.00"), (self.rock, "0.10"), (self.legend, "6.00")):
            StorePrice.objects.create(printing=card.default_printing, store="cardkingdom", cash=D(cash), cash_foil=D("9.00"), as_of=timezone.now())

    def names(self, **kw):
        return [(r["card"].name, r["quantity"]) for r in selling.sell_list(self.user, **kw)]

    def test_only_spare_copies_best_paid_first(self):
        self.own(self.bolt, 4)
        self.own(self.legend, 1)
        self.own(self.rock, 2)
        self.own(self.legend, 3, user=self.other)
        self.deck("Mine", self.bolt)
        self.assertEqual(self.names(), [(self.legend.name, 1), (self.bolt.name, 3), (self.rock.name, 2)])
        self.assertEqual(self.names(minimum=D("1")), [(self.legend.name, 1), (self.bolt.name, 3)])
        self.assertEqual(self.names(extras=True), [(self.bolt.name, 3), (self.rock.name, 1)])
        wishlists.add(wishlists.get_list(self.user, "Wants"), self.bolt, 2)
        self.assertEqual(self.names(minimum=D("1")), [(self.legend.name, 1), (self.bolt.name, 1)])

    def test_a_decks_box_is_left_alone(self):
        deck = self.deck("Boxed", self.bolt)
        deck.source_binder = "Boxed"
        deck.save()
        self.own(self.bolt, 1, location="Boxed", finish="foil")
        loose = self.own(self.bolt, 1, location="Trades")
        self.assertEqual([r["copy"].pk for r in selling.sell_list(self.user)], [loose.pk])

    def test_wear_and_language(self):
        self.assertEqual((worn(D("2.00"), "NM"), worn(D("2.00"), "LP"), worn(None, "LP")), (D("2.00"), D("1.60"), None))
        self.own(self.bolt, 1, condition="LP")
        self.own(self.bolt, 1, condition="DMG")
        self.own(self.bolt, 1, language="ja")
        self.assertEqual([(r["cash"], r["quantity"]) for r in selling.sell_list(self.user)], [(D("1.60"), 1)])
        Printing.objects.filter(pk=self.bolt.default_printing_id).update(price_retail=D("10.00"))
        self.assertEqual(values.collection_value(self.user)[0], D("21.00"))  # 8 + 3 + 10

    def test_page_keep_sold_and_csv(self):
        copy = self.own(self.bolt, 3)
        url = reverse("collection:selling")
        self.assertContains(self.client.get(url), "3× " + self.bolt.name)
        self.assertIn(self.bolt.name, self.client.get(reverse("collection:selling_export")).content.decode())
        self.client.post(reverse("collection:sell_sold", args=[copy.pk]), {"quantity": 2})
        copy.refresh_from_db()
        self.assertEqual(copy.quantity, 1)
        self.client.post(reverse("collection:sell_keep", args=[self.bolt.pk]))
        self.assertEqual(self.names(), [])
        self.assertContains(self.client.get(url), "keeping")
        self.client.post(reverse("collection:sell_keep", args=[self.bolt.pk]), {"keep": "0"})
        self.assertFalse(KeptCard.objects.exists())
        self.client.post(reverse("collection:sell_sold", args=[copy.pk]), {"quantity": 9})
        self.assertFalse(OwnedCopy.objects.exists())
        theirs = self.own(self.bolt, 1, user=self.other)
        self.assertEqual(self.client.post(reverse("collection:sell_sold", args=[theirs.pk])).status_code, 404)

    def test_card_kingdom_buying_prices(self):
        p = self.bolt.default_printing
        row = {"scryfall_id": str(p.pk), "name": "Test Bolt", "is_foil": "false", "price_retail": "2.50", "qty_retail": 0, "price_buy": "1.10", "url": "mtg/x/b"}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "list.json"
            path.write_text(json.dumps({"data": [{**row, "qty_buying": 4}, {**row, "is_foil": "true", "qty_buying": 0, "qty_retail": 1}]}), encoding="utf-8")
            stores.import_prices("cardkingdom", path)
        s = StorePrice.objects.get()
        self.assertEqual((s.price, s.cash, s.price_foil, s.cash_foil), (None, D("1.10"), D("2.50"), None))
        self.assertContains(self.client.get(reverse("cards:detail", args=[self.bolt.pk])), "Card Kingdom pays")


class TcgplayerTests(DeckTestBase):
    def client_for(self, stamp, down=False):
        def answer(request):
            path = request.url.path
            if path.endswith("last-updated.txt"):
                return httpx.Response(200, text=stamp)
            if path.endswith("groups"):
                return httpx.Response(200, json={"results": [{"groupId": 7}, {"groupId": 8}]})
            if path.endswith("/8/prices") and down:
                return httpx.Response(500)
            entry = {"productId": 55, "lowPrice": 1, "midPrice": 2, "highPrice": 900, "marketPrice": 1.5, "subTypeName": "Normal"}
            return httpx.Response(200, json={"results": [entry, {**entry, "subTypeName": "Foil", "marketPrice": None}, {**entry, "productId": 56}]
                                             if path.endswith("/7/prices") else []})
        return httpx.Client(transport=httpx.MockTransport(answer))

    def test_low_mid_market(self):
        p = self.bolt.default_printing
        Printing.objects.filter(pk=p.pk).update(tcgplayer_id=55, price_retail_foil=D("7.00"))
        day = "2027-01-01T20:05:48+0000"
        self.assertEqual(tcgplayer.sync_tcgplayer(client=self.client_for(day), pause=0), 2)
        self.assertEqual(tcgplayer.sync_tcgplayer(client=self.client_for(day), pause=0), 0)  # nothing newer
        p = Printing.objects.get(pk=p.pk)
        self.assertEqual([(r["label"], r["low"], r["mid"], r["market"]) for r in tcgplayer.table(p)],
                         [("Normal", D("1"), D("2"), D("1.5")), ("Foil", D("1"), D("2"), D("7.00"))])
        page = self.client.get(reverse("cards:detail", args=[self.bolt.pk]))
        self.assertContains(page, "<th>Mid</th>")
        self.assertEqual(page.context["cheapest"], D("1"))  # the low, not the market price
        TcgPrice.objects.update(low=D("0.10"), market=D("5"))
        self.assertNotEqual(tcgplayer.lowest([p]), D("0.10"))  # a junk listing
        TcgPrice.objects.update(low=D("1"), market=D("1.50"))
        with self.assertLogs("cards.tcgplayer", "WARNING"):  # one set failing keeps the rest
            self.assertEqual(tcgplayer.sync_tcgplayer(client=self.client_for("2027-01-02T20:05:48+0000", down=True), pause=0), 2)
        self.assertEqual(TcgPrice.objects.count(), 2)
