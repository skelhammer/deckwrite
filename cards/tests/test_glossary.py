import json
import tempfile
from pathlib import Path

import httpx
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from cards import glossary, glossary_text
from cards.models import Card
from cards.scryfall import ScryfallClient
from cards.templatetags.mtg import rules


def make(name, text, keywords, **extra):
    import uuid

    return Card.objects.create(
        oracle_id=uuid.uuid4(), name=name, oracle_text=text, keywords=keywords, type_line="Creature", legalities={}, **extra)


class GlossaryTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        settings = override_settings(DATA_DIR=Path(folder.name))
        settings.enable()
        self.addCleanup(settings.disable)
        self.bird = make("Test Bird", "Flying\nZoomies 2 (This creature is <very> fast.)", ["Flying", "Zoomies"])
        make("Test Pirate", "Party Trick — Draw a card.", ["Party Trick"])
        self.client.force_login(get_user_model().objects.create_user("reader", password="x"))

    def test_sources_and_kinds(self):
        entries = glossary.entries()
        self.assertEqual(entries["flying"]["text"], glossary_text.PLAIN["Flying"][1])  # our wording wins
        self.assertEqual(entries["zoomies"]["text"], "This creature is <very> fast.")  # else the card's own
        self.assertEqual(entries["zoomies"]["source"]["name"], "Test Bird")
        self.assertEqual(entries["party trick"]["kind"], "name")

    def test_sync_brings_new_keywords(self):
        lists = {"keyword-abilities": ["Flying", "Brandnew"], "keyword-actions": [], "ability-words": ["Party Trick"], "flavor-words": []}
        transport = httpx.MockTransport(lambda r: httpx.Response(200, json={"data": lists[r.url.path.rsplit("/", 1)[1]]}))
        with ScryfallClient(transport=transport) as client:
            glossary.save_lists(client)
        entries = glossary.entries()
        self.assertEqual(entries["brandnew"]["kind"], "ability")
        self.assertEqual(entries["party trick"]["kind"], "word")

    def test_broken_answer_keeps_the_old_lists(self):
        glossary.lists_file().parent.mkdir(parents=True)
        glossary.lists_file().write_text(json.dumps({"keyword-abilities": ["Flying"]}))
        with ScryfallClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"data": []}))) as client:
            with self.assertRaises(ValueError):
                glossary.save_lists(client)
        self.assertIn("flying", glossary.load_lists())

    def test_card_text_explains_its_keywords(self):
        html = rules(self.bird.oracle_text, self.bird.keywords)
        self.assertEqual(html.count('class="kw"'), 2)
        self.assertNotIn("<very>", html)
        self.assertNotIn("\x00", html)
        self.assertNotIn("kw", rules(self.bird.oracle_text))
        self.assertIn(">Equip</a> {2}".replace(" {2}", ""), rules("Equipped creature has haste.\nEquip {2}", ["Equip"]))

    def test_pages(self):
        url = reverse("cards:glossary")
        self.assertContains(self.client.get(url), "Zoomies")
        self.assertNotContains(self.client.get(url), "Party Trick")
        self.assertContains(self.client.get(url + "?tab=names"), "Party Trick")
        self.assertContains(self.client.get(url + "?tab=rules"), "Winning and losing")
        self.assertContains(self.client.get(url + "?tab=terms"), "Voltron")
        found = self.client.get(reverse("cards:search"), {"keyword": "zoomies"})
        self.assertEqual([c.name for c in found.context["page"]], ["Test Bird"])

    def test_breadcrumbs(self):
        page = self.client.get(reverse("cards:detail", args=[self.bird.pk]))
        self.assertContains(page, 'class="crumbs"', count=1)
        self.assertContains(page, '<li aria-current="page">Test Bird</li>', html=True)
        self.assertNotContains(self.client.get(reverse("cards:search")), 'class="crumbs"')
