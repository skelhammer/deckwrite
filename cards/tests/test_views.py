from django.test import SimpleTestCase
from unittest import mock

import httpx
from django.contrib.auth import get_user_model
from django.urls import reverse

from cards.templatetags.mtg import mana, rules, typeicon
from cards import images
from cards.models import Card, SyncLog
from cards.scryfall import ScryfallClient
from cards.search import CardSearchForm, find_tag, search_cards
from cards.sync import SyncAlreadyRunning

from . import factories as f
from .test_sync import SyncTestBase


class LoadedTestCase(SyncTestBase):
    """Each test starts with the fake bulk data synced and a logged-in user."""

    def setUp(self):
        super().setUp()
        self.sync()
        self.user = get_user_model().objects.create_user("player", password="not-a-real-password-1")
        self.client.force_login(self.user)


class SearchTests(LoadedTestCase):
    def names(self, **data):
        return [c.name for c in search_cards(data)]

    def test_name_search_ranks_exact_and_legend_prefix_first(self):
        self.assertEqual(self.names(q="testa")[0], "Testa, the Unifier")
        self.assertIn("Test Bolt", self.names(q="tset bolt"))  # typo-tolerant

    def test_whole_words_beat_substrings_and_popular_cards_lead(self):
        # "test" is a whole word in both Test cards; Test Rock is more played. "Testa" only contains it.
        self.assertEqual(self.names(q="test"), ["Test Rock", "Test Bolt", "Testa, the Unifier"])
        self.assertEqual(self.names(q="bolt test")[0], "Test Bolt")  # every word, any order

    def test_search_page_defaults_to_best_match(self):
        response = self.client.get(reverse("cards:search"), {"q": "test bolt", "sort": ""})
        self.assertEqual([c.name for c in response.context["page"]][0], "Test Bolt")
        self.assertContains(response, '<option value="" selected>Best match</option>', html=True)

    def test_color_identity_within(self):
        self.assertEqual(set(self.names(colors=["R"])), {"Test Bolt", "Test Rock", "Arena Only Thing"})  # colorless fits anywhere

    def test_format_and_tag_filters(self):
        self.assertNotIn("Testa, the Unifier", self.names(format="commander"))
        # "ramp" includes its sub-tag "mana-rock".
        self.assertEqual(set(self.names(tag="ramp")), {"Day Side // Night Side", "Test Rock"})
        self.assertEqual(self.names(tag="mana-rock"), ["Test Rock"])

    def test_tag_aliases_are_forgiving(self):
        for name in ("sweeper", "board-wipe", "board wipe", "boardwipe", "Wipe"):
            with self.subTest(name=name):
                tag = find_tag(name)
                self.assertIsNotNone(tag)
                self.assertEqual(tag.slug, "sweeper")
        self.assertIsNone(find_tag("no-such-tag"))

    def test_price_mv_and_flags(self):
        self.assertNotIn("Test Bolt", self.names(max_price="0.40"))
        self.assertIn("Test Bolt", self.names(max_price="0.50"))
        self.assertEqual(self.names(mv_min=2, mv_max=2, sort="mv"), ["Test Rock", "Two Sided Reprint"])
        self.assertEqual(self.names(game_changer=True), ["Test Rock"])
        self.assertEqual(self.names(commander=True), ["Testa, the Unifier"])

    def test_unknown_tag_is_a_form_error(self):
        form = CardSearchForm({"tag": "definitely-not-a-tag"})
        self.assertFalse(form.is_valid())
        self.assertIn("tag", form.errors)


class PageTests(LoadedTestCase):
    def test_login_required(self):
        self.client.logout()
        for url in (reverse("home"), reverse("cards:search"), reverse("cards:settings")):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 302, url)
            self.assertIn(reverse("login"), response["Location"])

    def test_login_page_is_public(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse("login")).status_code, 200)

    def test_home(self):
        response = self.client.get(reverse("home"))
        self.assertContains(response, "No decks yet")
        self.assertContains(response, "Import from ManaBox")

    def test_search_page_grid_and_list(self):
        response = self.client.get(reverse("cards:search"), {"q": "bolt"})
        self.assertContains(response, "Test Bolt")
        self.assertContains(response, reverse("cards:image", args=[Card.objects.get(name="Test Bolt").default_printing_id, "normal", 0]))
        response = self.client.get(reverse("cards:search"), {"q": "bolt", "view": "list"})
        self.assertContains(response, "$0.50")

    def test_search_start_page_and_filter_chips(self):
        start = self.client.get(reverse("cards:search"))
        self.assertContains(start, "Find cards that do a job")
        response = self.client.get(reverse("cards:search"), {"q": "test", "type": "instant", "mv_max": "0", "sort": "name"})
        self.assertContains(response, "Type: instant")
        self.assertContains(response, "Mana value 0 or less")
        self.assertContains(response, 'name="mv_max" min="0" step="1" value="0"')
        self.assertIn({"label": "Type: instant", "query": "q=test&mv_max=0&sort=name"}, response.context["chips"])

    def test_search_page_shows_tag_error(self):
        response = self.client.get(reverse("cards:search"), {"tag": "nope-nope"})
        self.assertContains(response, "No tag called")

    def test_card_panel(self):
        card = Card.objects.get(name="Day Side // Night Side")
        response = self.client.get(reverse("cards:panel", args=[card.pk]))
        self.assertContains(response, "Day text.")
        self.assertContains(response, "Open card page")
        self.assertNotContains(response, "<html")  # a fragment for the pop-up, not a page

    def test_detail_page(self):
        card = Card.objects.get(name="Day Side // Night Side")
        response = self.client.get(reverse("cards:detail", args=[card.pk]))
        self.assertContains(response, 'class="arthero')  # the art banner
        self.assertContains(response, 'class="version"')  # one row per printing
        self.assertContains(response, "Day text.")
        self.assertContains(response, "Night text.")  # each face gets its own section
        self.assertContains(response, "/normal/1.jpg")  # and the back face its picture
        self.assertContains(response, "Not legal")  # Standard
        self.assertContains(response, "ramp")  # its tag
        self.assertContains(response, "Commander")  # legality row from the seeded format profiles

    def test_settings_page_and_sync_button(self):
        self.user.is_staff = True
        self.user.save()
        self.assertContains(self.client.get(reverse("cards:settings")), "Sync card data")
        with mock.patch("cards.views.start_sync_in_background") as start:
            response = self.client.post(reverse("cards:sync"), {"force": "1"})
        start.assert_called_once_with(force=True)
        self.assertRedirects(response, reverse("cards:settings"))
        with mock.patch("cards.views.start_sync_in_background", side_effect=SyncAlreadyRunning):
            response = self.client.post(reverse("cards:sync"), follow=True)
        self.assertContains(response, "already running")

    def test_sync_button_requires_post(self):
        self.assertEqual(self.client.get(reverse("cards:sync")).status_code, 405)

    def test_sync_status_json(self):
        data = self.client.get(reverse("cards:sync_status")).json()
        self.assertEqual(data["status"], SyncLog.Status.SUCCESS)


class ImageConnectionTests(LoadedTestCase):
    def test_downloads_share_one_connection(self):
        with mock.patch.object(images, "ScryfallClient") as made, mock.patch.object(images, "_shared", None):
            made.return_value.fetch_image.return_value = b"x"
            for card in Card.objects.filter(name__in=["Test Bolt", "Test Rock"]):
                images.get_image(card.default_printing, "small", 0)
        self.assertEqual((made.call_count, made.return_value.fetch_image.call_count), (1, 2))
        made.return_value.close.assert_not_called()


class ImageCacheTests(LoadedTestCase):
    def test_downloads_once_then_serves_from_disk(self):
        printing = Card.objects.get(name="Test Bolt").default_printing
        hits = []

        def handler(request):
            hits.append(request.url)
            return httpx.Response(200, content=b"\xff\xd8fake-jpeg")

        with ScryfallClient(transport=httpx.MockTransport(handler)) as client:
            path = images.get_image(printing, "normal", 0, client=client)
            again = images.get_image(printing, "normal", 0, client=client)
        self.assertEqual(path, again)
        self.assertEqual(len(hits), 1)
        self.assertEqual(path.read_bytes(), b"\xff\xd8fake-jpeg")

        response = self.client.get(reverse("cards:image", args=[printing.pk, "normal", 0]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), b"\xff\xd8fake-jpeg")
        response.close()

    def test_bad_size_and_missing_face(self):
        printing = Card.objects.get(name="Test Bolt").default_printing
        self.assertEqual(self.client.get(reverse("cards:image", args=[printing.pk, "huge", 0])).status_code, 404)
        self.assertEqual(self.client.get(reverse("cards:image", args=[printing.pk, "small", 3])).status_code, 404)


class SymbolTests(SimpleTestCase):
    def test_symbols_use_the_magic_font_and_stay_escaped(self):
        self.assertIn("&#xe61a;", mana("{T}: Add {G}"))
        self.assertIn("&#xe618;", mana("{G/P}"))
        self.assertIn("ZZ</i>", mana("{ZZ}"))  # not in the font: the letters
        self.assertNotIn("<script", mana("{<script>}<script>"))
        self.assertIn("+1 loyalty", rules("+1: Draw a card."))
        self.assertEqual(rules("I, II — Draw.").count("Chapter"), 2)
        self.assertIn("e61f", typeicon("Legendary Artifact Creature — Golem"))
        self.assertEqual(typeicon("Ramp"), "")
