from django.urls import reverse

from cards.models import Printing, Set
from collection.models import WishList
from collection.tests.test_decks import DeckTestBase


class SetTests(DeckTestBase):
    def setUp(self):
        super().setUp()
        Set.objects.create(code="tst", name="Test Set", set_type="expansion")
        self.total = Printing.objects.filter(set_code="tst").count()

    def test_list_shows_percent_collected(self):
        self.own(self.bolt)
        page = self.client.get(reverse("cards:sets"))
        row = next(r for r in page.context["rows"] if r["set"].code == "tst")
        self.assertEqual((row["have"], row["total"]), (1, self.total))
        mine = self.client.get(reverse("cards:sets") + "?mine=1&kind=commander")
        self.assertEqual(mine.context["rows"], [])

    def test_detail_marks_missing_and_filters(self):
        self.own(self.bolt)
        page = self.client.get(reverse("cards:set", args=["tst"]) + "?show=missing")
        names = [p.card.name for p in page.context["printings"]]
        self.assertNotIn("Test Bolt", names)
        self.assertEqual(len(names), self.total - 1)

    def test_missing_go_to_a_wish_list(self):
        self.own(self.bolt)
        self.client.post(reverse("cards:set_missing", args=["tst"]))
        wl = WishList.objects.get(owner=self.user)
        self.assertEqual(wl.name, "Test Set: missing")
        self.assertEqual(wl.items.count(), self.total - 1)
        self.assertTrue(all(i.printing_id for i in wl.items.all()))


class RulingTests(DeckTestBase):
    def test_rulings_import_and_show(self):
        import gzip
        import json
        import tempfile
        from pathlib import Path

        from cards.models import Ruling
        from cards.sync import import_rulings

        rows = [
            {"oracle_id": str(self.bolt.pk), "source": "wotc", "published_at": "2020-01-01", "comment": "It deals {1} damage less on Tuesdays."},
            {"oracle_id": "00000000-0000-0000-0000-000000000000", "source": "wotc", "published_at": "2020-01-01", "comment": "Unknown card."},
        ]
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "rulings.jsonl.gz"
            with gzip.open(path, "wt", encoding="utf-8") as fh:
                fh.write("\n".join(json.dumps(r) for r in rows))
            self.assertEqual(import_rulings(path), 1)
            self.assertEqual(import_rulings(path), 1)  # replaced, not doubled
        self.assertEqual(Ruling.objects.count(), 1)
        page = self.client.get(reverse("cards:detail", args=[self.bolt.pk]))
        self.assertContains(page, "less on Tuesdays")


class SavedSearchTests(DeckTestBase):
    def test_save_run_and_forget(self):
        from collection.models import SavedSearch

        response = self.client.post(reverse("cards:search_save"), {"name": "Cheap red", "query": "q=bolt&colors=R&page=3&tag="})
        saved = SavedSearch.objects.get(owner=self.user)
        self.assertEqual(saved.query, "q=bolt&colors=R")
        self.assertRedirects(response, reverse("cards:search") + "?q=bolt&colors=R", fetch_redirect_response=False)
        page = self.client.get(reverse("cards:search"))
        self.assertContains(page, "Cheap red")
        self.client.post(reverse("cards:search_save"), {"name": "Cheap red", "query": "q=rock"})
        self.assertEqual(SavedSearch.objects.get(owner=self.user).query, "q=rock")
        other = SavedSearch.objects.create(owner=self.other, name="Theirs", query="q=x")
        self.assertEqual(self.client.post(reverse("cards:search_forget", args=[other.pk])).status_code, 404)
        self.assertNotContains(self.client.get(reverse("cards:search")), "Theirs")
        self.client.post(reverse("cards:search_forget", args=[saved.pk]))
        self.assertFalse(SavedSearch.objects.filter(owner=self.user).exists())


class StorePriceTests(DeckTestBase):
    def test_store_links_only_to_known_stores_over_https(self):
        from cards.sync import _buy_links

        data = {"purchase_uris": {
            "tcgplayer": "https://partner.tcgplayer.com/c/1?u=x",
            "cardmarket": "http://www.cardmarket.com/x",
            "cardhoarder": "https://evil.example/cardhoarder.com",
            "other": "https://www.cardkingdom.com/x",
        }}
        self.assertEqual(_buy_links(data), {"tcgplayer": "https://partner.tcgplayer.com/c/1?u=x"})

    def test_card_page_links_to_tcgplayer_and_scryfall(self):
        p = self.bolt.default_printing
        p.buy_links = {"tcgplayer": "https://www.tcgplayer.com/x", "cardmarket": "https://www.cardmarket.com/x", "cardhoarder": "https://www.cardhoarder.com/x"}
        p.save()
        page = self.client.get(reverse("cards:detail", args=[self.bolt.pk]))
        self.assertContains(page, 'href="https://www.tcgplayer.com/x"')
        self.assertNotContains(page, "ardmarket")  # only the American store
        self.assertNotContains(page, "ardhoarder")
        self.assertContains(page, f"https://scryfall.com/card/{p.set_code}/{p.collector_number}")


class TokenImportTests(DeckTestBase):
    def test_import_links_cards_to_their_tokens(self):
        import gzip, json, tempfile, uuid, pathlib

        from cards.models import Token
        from cards.sync import import_tokens

        tid = str(uuid.uuid4())
        rows = [
            {"id": str(uuid.uuid4()), "oracle_id": str(self.bolt.pk), "layout": "normal", "name": self.bolt.name,
             "all_parts": [{"component": "token", "id": tid, "name": "Testling"}, {"component": "combo_piece", "id": str(uuid.uuid4()), "name": "x"}]},
            {"id": tid, "layout": "token", "lang": "en", "name": "Testling", "type_line": "Token Creature — Testling", "power": "2", "toughness": "2",
             "image_uris": {"normal": "https://cards.scryfall.io/normal/front/a/b/x.jpg"}},
        ]
        with tempfile.TemporaryDirectory() as d:
            path = pathlib.Path(d) / "default.jsonl.gz"
            with gzip.open(path, "wt", encoding="utf-8") as f:
                f.write("\n".join(json.dumps(r) for r in rows))
            self.assertEqual(import_tokens(path), 1)
        self.bolt.refresh_from_db()
        self.assertEqual(self.bolt.tokens, [tid])
        self.assertEqual(Token.objects.get().label, "2/2 Testling")


class SymbolTests(DeckTestBase):
    def test_set_icon_and_cost(self):
        from types import SimpleNamespace as N

        from cards.templatetags.mtg import cost, seticon

        mark = seticon(N(set_code="SOC", rarity="mythic"))
        self.assertIn('class="si mythic"', mark)
        self.assertIn(reverse("cards:set_icon", args=["soc"]), mark)
        self.assertEqual([seticon(""), seticon(None), seticon('x")<b>')], ["", "", ""])
        self.assertEqual(cost(N(mana_cost="", card_faces=[])), "")
        self.assertIn("cU", cost(N(mana_cost="", card_faces=[{"mana_cost": "{1}{U}"}, {"mana_cost": ""}])))

    def test_missing_icons_are_downloaded_once(self):
        import tempfile
        from pathlib import Path
        from unittest import mock

        from cards import set_icons
        from cards.models import Set

        for code in ("soc", "psoc"):  # a set and its promos share a symbol
            Set.objects.create(code=code, name=code, icon_url="https://svgs.scryfall.io/sets/soc.svg?1")
        client = mock.Mock()
        client.fetch_image.return_value = b"<svg/>"
        with tempfile.TemporaryDirectory() as tmp, self.settings(DATA_DIR=Path(tmp)):
            self.assertEqual([set_icons.fetch_missing(client), set_icons.fetch_missing(client)], [1, 0])
            page = self.client.get(reverse("cards:set_icon", args=["psoc"]))
            self.assertEqual(b"".join(page.streaming_content), b"<svg/>")
            for close in page._resource_closers:  # page.close() would end the database connection too
                close()
