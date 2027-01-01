import json
import re
import subprocess
import uuid
from unittest import mock

from django.test import override_settings
from django.urls import reverse

from cards.models import Card
from cards.tests import factories as f
from collection import ai, edhrec
from collection.models import AiQuestion, DeckSlot

from .test_decks import DeckTestBase


class AiTests(DeckTestBase):
    def setUp(self):
        super().setUp()
        self.dfc = Card.objects.get(pk=f.ORACLE_DFC)
        self.user.is_staff = True  # asking spends the owner's Claude plan
        self.user.save()

    def test_page_opens_without_the_slow_parts(self):
        """The AI library takes seconds to load and the card names a while to read; an empty page needs neither."""
        with mock.patch.dict("sys.modules", {"anthropic": None}), mock.patch("collection.decklist.card_name_index") as index:
            self.assertEqual(self.client.get(reverse("collection:ask")).status_code, 200)
        index.assert_not_called()

    def test_deck_context_lists_cards_problems_and_owned_options(self):
        deck = self.deck("Ask me", self.bolt)
        self.own(self.rock)
        text = ai.deck_context(deck)
        self.assertIn("1 Test Bolt", text)
        self.assertIn("[not owned]", text)
        self.assertIn("Problem:", text)
        self.assertIn("Test Rock", text.split("could play")[1])

    def popular_deck(self):
        self.legend.legalities["commander"] = "legal"
        self.legend.color_identity = ["R"]
        self.legend.save()
        deck = self.deck("Popular", self.legend, board=DeckSlot.Board.COMMANDER)
        page = {"container": {"json_dict": {"cardlists": [{"header": "Top", "cardviews": [
            {"name": n, "num_decks": d, "potential_decks": 100, "synergy": 0.2}
            for n, d in (("Test Bolt", 80), ("Test Rock", 60), ("Day Side", 50), ("Arena Only Thing", 40), ("Not Real", 90))]}]}}}
        return deck, page

    def test_context_has_rules_text_prices_and_popular_cards(self):
        deck, page = self.popular_deck()
        self.own(self.rock)
        with mock.patch.object(edhrec, "fetch", return_value=(page, 0)):
            text = ai.deck_context(deck)
        popular = text.split("Cards other players run")[1]
        self.assertIn("1 Test Bolt {R} — Instant — $0.50 [in 80% of decks, synergy +20%] | Deal 3 damage to any target.", popular)
        self.assertRegex(popular, r"Test Rock.*\[owned, free to use\]")
        # Outside the commander's colors, not legal in the format, or not a card we know.
        for name in ("Day Side", "Arena Only Thing", "Not Real"):
            self.assertNotIn(name, popular)

    def test_everything_owned_is_listed(self):
        """Cards in other colors and in other decks too, or it says the player doesn't have them."""
        deck, page = self.popular_deck()
        self.own(self.rock)
        self.own(self.dfc)
        self.deck("Elsewhere", self.dfc)
        Card.objects.create(oracle_id=uuid.uuid4(), name="Greta, Test Elf", type_line="Legendary Creature — Elf", color_identity=["G"],
                            legalities={"commander": "legal"}, oracle_text="Elves are nice.")
        with mock.patch.object(edhrec, "fetch", return_value=(page, 0)):
            text = ai.deck_context(deck, "what about Greta, or test bolt?")
            self.assertIn("Greta", ai.deck_context(deck, "would greta, test elf be better?").split("the question names")[1])
        others = text.split("Every other card the player owns")[1]
        self.assertRegex(others, rf"{re.escape(self.dfc.name)} \[in Elsewhere\]")
        self.assertNotIn("Test Rock", others)  # already listed in full
        self.assertIn("Test Bolt", text.split("the question names")[1].split("Every other")[0])
        self.assertNotIn("[owned]", text.split("the question names")[1].split("Every other")[0])

    def test_owned_legends_are_offered_as_commanders(self):
        deck, page = self.popular_deck()
        other = Card.objects.get(pk=self.dfc.pk)
        Card.objects.filter(pk=other.pk).update(type_line="Legendary Creature — Elf", legalities={"commander": "legal"})
        self.own(other)
        with mock.patch.object(edhrec, "fetch", return_value=(page, 0)):
            leaders = ai.deck_context(deck).split("Commanders the deck could switch to")[1]
        self.assertIn(other.name, leaders.split("\n\n")[0])
        self.assertIn("; owned]", leaders)

    def test_context_without_edhrec_still_works(self):
        deck, _ = self.popular_deck()
        with mock.patch.object(edhrec, "fetch", side_effect=edhrec.LookupFailed("offline")):
            self.assertIn("EDHREC couldn't be reached", ai.deck_context(deck))

    def test_arena_deck_gets_wildcards_instead_of_prices(self):
        deck = self.deck("Online", self.bolt)
        deck.platform = "arena"
        deck.save()
        self.bolt.arena_rarity = "common"
        self.bolt.save()
        text = ai.deck_context(deck)
        self.assertIn("common wildcard", text)
        self.assertNotIn("$", text)

    def test_cli_runs_without_tools_or_api_keys(self):
        done = subprocess.CompletedProcess([], 0, stdout=json.dumps({"result": "Play more [[Test Rock]].", "is_error": False}), stderr="")
        with mock.patch.object(ai, "cli_path", return_value="claude"), mock.patch.dict("os.environ", {"ANTHROPIC_API_KEY": "secret"}), \
                mock.patch.object(ai.subprocess, "run", return_value=done) as run:
            self.assertEqual(ai.ask_cli("hello"), "Play more [[Test Rock]].")
        args, kwargs = run.call_args
        self.assertIn("--tools", args[0])
        self.assertEqual(args[0][args[0].index("--tools") + 1], "")
        self.assertNotIn("ANTHROPIC_API_KEY", kwargs["env"])
        self.assertEqual(kwargs["input"], "hello")

    def test_cli_error_is_reported(self):
        done = subprocess.CompletedProcess([], 1, stdout="", stderr="Not logged in\n")
        with mock.patch.object(ai, "cli_path", return_value="claude"), mock.patch.object(ai.subprocess, "run", return_value=done):
            with self.assertRaisesMessage(ai.AiUnavailable, "Not logged in"):
                ai.ask_cli("hi")

    def test_render_is_safe_and_links_cards(self):
        html = ai.render("### Plan\n- Add [[Test Rock]]\n- <script>x</script> **now**", lambda n: f"<a>{n}</a>")
        self.assertIn("<h3>Plan</h3>", html)
        self.assertIn("<li>Add <a>Test Rock</a></li>", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("<b>now</b>", html)
        names = []
        ai.render("[[Teferi's Protection]]", lambda n: names.append(n) or "")
        self.assertEqual(names, ["Teferi's Protection"])

    def test_ask_page_flow(self):
        deck = self.deck("Ask me", self.bolt)
        with mock.patch.object(ai, "backends", return_value=[("cli", "Claude Code")]), \
                mock.patch.object(ai, "start", side_effect=lambda q, b: ai.run(q.pk, b)), \
                mock.patch.object(ai, "ask", return_value="Try [[Test Rock]]."):
            self.client.post(reverse("decks:ask_post", args=[deck.pk]), {"question": "What now?", "backend": "cli"})
        q = AiQuestion.objects.get()
        self.assertEqual((q.status, q.deck), ("done", deck))
        page = self.client.get(reverse("decks:ask", args=[deck.pk]))
        self.assertContains(page, f'href="{reverse("cards:detail", args=[self.rock.pk])}"')

    def test_no_backend_says_how_to_set_up(self):
        with mock.patch.object(ai, "backends", return_value=[]):
            page = self.client.get(reverse("collection:ask"))
            self.assertContains(page, "No AI is set up")
            self.client.post(reverse("collection:ask_post"), {"question": "Hi"})
        self.assertFalse(AiQuestion.objects.exists())

    def test_questions_are_private(self):
        theirs = self.deck("Theirs", self.bolt, user=self.other)
        self.assertEqual(self.client.get(reverse("decks:ask", args=[theirs.pk])).status_code, 404)
        q = AiQuestion.objects.create(owner=self.other, question="secret plan", status="done", answer="x")
        self.assertNotContains(self.client.get(reverse("collection:ask")), "secret plan")
        self.assertEqual(self.client.post(reverse("collection:ask_delete", args=[q.pk])).status_code, 404)
