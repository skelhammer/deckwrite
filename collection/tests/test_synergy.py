import json
import tempfile
from pathlib import Path
from unittest import mock

from django.test import override_settings
from django.urls import reverse

from collection import edhrec
from collection.models import DeckSlot
from collection.synergy import synergy

from .test_decks import DeckTestBase


def page(*names, themes=()):
    return {"panels": {"taglinks": [{"value": n, "slug": s, "count": 5} for n, s in themes]},
            "container": {"json_dict": {"cardlists": [{"header": "Top", "cardviews": [
                {"name": n, "num_decks": 500, "potential_decks": 1000, "synergy": 0.3} for n in names]}]}}}


class SynergyTests(DeckTestBase):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        settings = override_settings(DATA_DIR=Path(folder.name))
        settings.enable()
        self.addCleanup(settings.disable)
        self.together = self.deck("Together", self.bolt, self.rock)
        DeckSlot.objects.create(deck=self.together, card=self.legend, board=DeckSlot.Board.COMMANDER)
        self.url = reverse("decks:synergy", args=[self.together.pk])
        self.commander_page = edhrec.slug([self.legend.name])

    def save(self, name, data):
        path = edhrec._path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")

    def score(self):
        return synergy(self.together, list(self.together.slots.select_related("card")))

    def test_no_grade_without_the_commanders_page(self):
        result = self.score()
        self.assertEqual((result["complete"], result["letter"], result["score"]), (False, "", None))
        self.save(self.commander_page, page(self.bolt.name, self.rock.name))
        result = self.score()
        self.assertTrue(result["complete"] and result["letter"])
        self.assertEqual(result["score"], round(sum(p["points"] for p in result["parts"])))

    def test_no_grade_until_a_picked_themes_page_is_looked_up(self):
        self.save(self.commander_page, page(self.bolt.name, themes=[("Mill", "mill")]))
        self.together.plan_theme = "Mill"
        self.assertFalse(self.score()["complete"])
        self.save("tags/mill", {"no_page": True})  # looked up, and there is none
        self.assertTrue(self.score()["complete"])

    def test_deck_page_opens_without_the_network_and_asks_for_the_score(self):
        with mock.patch("collection.edhrec._fetch", side_effect=AssertionError("no network here")):
            response = self.client.get(reverse("decks:view", args=[self.together.pk]))
        self.assertContains(response, f'data-synergy="{self.url}"')
        self.assertContains(response, "Not graded yet")
        self.save(self.commander_page, page(self.bolt.name))
        self.assertNotContains(self.client.get(reverse("decks:view", args=[self.together.pk])), "data-synergy=")

    def test_score_looks_up_the_commander_then_the_picked_themes(self):
        self.together.plan_theme = "Mill"  # known only from the commander's page
        self.together.save()
        asked = []

        def fetch(name, url, transport=None, refresh=False):
            asked.append(name)
            self.save(name, page(self.bolt.name, themes=[("Mill", "mill")]))
            return {}, 0

        with mock.patch("collection.edhrec._fetch", side_effect=fetch):
            response = self.client.get(self.url)
        self.assertEqual(asked, [self.commander_page, "tags/mill"])
        self.assertContains(response, "Suits the commander")
        self.assertNotContains(response, "data-synergy=")

    def test_offline_says_so_instead_of_grading(self):
        with mock.patch("collection.edhrec._fetch", side_effect=edhrec.LookupFailed("offline")):
            response = self.client.get(self.url)
        self.assertContains(response, "Not graded yet")
        self.assertNotContains(response, "/100")

    def test_needs_a_login(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)
