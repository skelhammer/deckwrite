import tempfile
import time
from pathlib import Path
from unittest import mock

import httpx
from django.test import override_settings
from django.urls import reverse

from cards.models import Card
from collection import edhrec
from collection.models import DeckSlot

from .test_decks import DeckTestBase

PAGE = {"container": {"json_dict": {"cardlists": [
    {"header": "Top Cards", "cardviews": [
        {"name": "Test Rock", "num_decks": 900, "potential_decks": 1000, "synergy": 0.1},
        {"name": "Test Bolt", "num_decks": 500, "potential_decks": 1000, "synergy": 0.0},
        {"name": "Not A Real Card", "num_decks": 10, "potential_decks": 1000},
    ]},
]}}}

THEME_PAGE = {"container": {"json_dict": {"cardlists": [{"header": "Top Cards", "cardviews": [{"name": "Test Bolt", "num_decks": 70, "potential_decks": 100}]}]}}}


class EdhrecTests(DeckTestBase):
    def test_slug(self):
        self.assertEqual(edhrec.slug(["Atraxa, Praetors' Voice"]), "atraxa-praetors-voice")
        self.assertEqual(edhrec.slug(["Tymna the Weaver", "Kraum, Ludevic's Opus"]), "kraum-ludevics-opus-tymna-the-weaver")
        self.assertEqual(edhrec.slug(["Day Side // Night Side"]), "day-side")

    def test_fetch_caches_and_falls_back(self):
        calls = []

        def handler(request):
            calls.append(str(request.url))
            return httpx.Response(200, json=PAGE)

        with tempfile.TemporaryDirectory() as tmp, override_settings(DATA_DIR=Path(tmp)):
            data, _ = edhrec.fetch(["Testa, the Unifier"], transport=httpx.MockTransport(handler))
            self.assertEqual(calls, ["https://json.edhrec.com/pages/commanders/testa-the-unifier.json"])
            edhrec.fetch(["Testa, the Unifier"], transport=httpx.MockTransport(handler))
            self.assertEqual(len(calls), 1)  # cached
            failing = httpx.MockTransport(lambda r: httpx.Response(503))
            data, _ = edhrec.fetch(["Testa, the Unifier"], transport=failing, refresh=True)
            self.assertEqual(data, PAGE)  # an old copy when the site is down
            with self.assertRaises(edhrec.LookupFailed):
                edhrec.fetch(["Someone Else"], transport=failing)

    def popular(self, deck, page=PAGE, **data):
        with mock.patch("collection.edhrec.fetch", return_value=(page, time.time())), mock.patch("collection.edhrec.fetch_tag", return_value=(THEME_PAGE, time.time())):
            return self.client.get(reverse("decks:popular", args=[deck.pk]), data)

    def names(self, response):
        return [r["card"].name for r in response.context["rows"]]

    def popular_deck(self):
        deck = self.deck("Pop", self.bolt)
        DeckSlot.objects.create(deck=deck, card=self.legend, board=DeckSlot.Board.COMMANDER)
        Card.objects.filter(pk=self.legend.pk).update(color_identity=["W", "U", "B", "R", "G"])
        return deck

    def test_page_marks_owned_and_in_deck(self):
        deck = self.popular_deck()
        self.own(self.rock)
        rows = self.popular(deck, show="all", sort="share").context["rows"]
        self.assertEqual([(r["card"].name, r["share"], r["owned"], r["in_deck"]) for r in rows], [("Test Rock", 90, 1, False), ("Test Bolt", 50, 0, True)])
        self.assertEqual(self.names(self.popular(deck)), ["Test Rock"])
        self.assertEqual(self.names(self.popular(deck, show="owned")), ["Test Rock"])
        self.assertEqual(self.names(self.popular(deck, show="all", sort="name", view="list")), ["Test Bolt", "Test Rock"])

    def test_a_card_under_two_headings_shows_once(self):
        lists = PAGE["container"]["json_dict"]["cardlists"]
        page = {"container": {"json_dict": {"cardlists": [*lists, {"header": "Mana Artifacts", "cardviews": lists[0]["cardviews"][:1]}]}}}
        deck = self.popular_deck()
        self.assertEqual(self.names(self.popular(deck, page, show="all", sort="share")), ["Test Rock", "Test Bolt"])
        self.assertEqual(self.names(self.popular(deck, page, show="all", kind="Mana Artifacts")), ["Test Rock"])

    def test_a_deck_with_a_theme_starts_with_decks_of_that_theme(self):
        deck = self.popular_deck()
        deck.plan_theme = "Angels"
        deck.save()
        self.assertEqual(self.names(self.popular(deck, show="all")), ["Test Bolt"])
        self.assertEqual(self.names(self.popular(deck, show="all", sort="share", **{"from": "commander"})), ["Test Rock", "Test Bolt"])

    def test_offline_message(self):
        deck = self.deck("Offline")
        DeckSlot.objects.create(deck=deck, card=self.legend, board=DeckSlot.Board.COMMANDER)
        with mock.patch("collection.edhrec.fetch", side_effect=edhrec.LookupFailed("down")):
            self.assertContains(self.client.get(reverse("decks:popular", args=[deck.pk])), "reach EDHREC")

    def test_popular_views_and_reasons(self):
        deck = self.popular_deck()
        page = self.popular(deck)
        self.assertEqual(page.context["view"], "list")
        why = {r["card"].name: r["why"] for r in page.context["rows"]}
        self.assertTrue(all(0 < len(w) <= 2 for w in why.values()))
        self.assertContains(page, 'class="rwhy"')
        self.assertContains(self.popular(deck, view="grid"), "cardgrid hearts")
        self.assertContains(self.popular(deck, view="compact"), "shares compact")
        self.assertEqual(self.popular(deck).context["view"], "compact")  # the last one picked is kept
        in_deck = [r for r in self.popular(deck, show="all").context["rows"] if r["in_deck"]]
        self.assertTrue(in_deck and not any(r["why"] for r in in_deck))

    def test_best_for_this_deck_comes_first(self):
        deck = self.popular_deck()
        page = self.popular(deck, show="all")
        self.assertEqual(page.context["sort"], "best")
        self.assertEqual(self.names(page), ["Test Bolt", "Test Rock"])  # a Game Changer doesn't suit this bracket
        deck.target_bracket = 3
        deck.save()
        self.assertEqual(self.names(self.popular(deck, show="all")), ["Test Rock", "Test Bolt"])
