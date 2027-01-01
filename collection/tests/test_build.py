import time
from decimal import Decimal
from unittest import mock

from django.urls import reverse

from cards.models import Card, Printing
from collection import edhrec
from collection.models import Deck, DeckSlot, WishItem

from .test_decks import DeckTestBase
from .test_plan import edhrec_page


class BuildTests(DeckTestBase):
    """A new deck around a commander: nothing is saved until it is created."""

    def setUp(self):
        super().setUp()
        self.url = reverse("decks:build")
        Card.objects.filter(pk=self.legend.pk).update(legalities={"commander": "legal"})
        Printing.objects.filter(card=self.rock).update(price_retail=Decimal("4.00"))
        for name, value in (("fetch", {"return_value": (edhrec_page(("Test Rock", 90), ("Test Bolt", 60)), time.time())}),
                            ("fetch_tag", {"side_effect": edhrec.LookupFailed("none")}), ("fetch_theme", {"side_effect": edhrec.LookupFailed("none")})):
            patcher = mock.patch(f"collection.edhrec.{name}", **value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def look(self, **data):
        return self.client.get(self.url, {"commander": self.legend.pk, "target_bracket": 4, **data})

    def names(self, response):
        return {i["card"].name: i for g in response.context["groups"] for i in g["items"]}

    def test_owned_legends_come_first_and_any_can_be_found(self):
        self.assertEqual(self.client.get(self.url).context["legends"], [])
        self.assertEqual([r["card"] for r in self.client.get(self.url, {"q": self.legend.name[:6]}).context["found"]], [self.legend])
        self.own(self.legend)
        self.assertEqual([r["card"] for r in self.client.get(self.url).context["legends"]], [self.legend])

    def test_only_a_legal_commander_can_lead(self):
        self.assertTemplateUsed(self.client.get(self.url, {"commander": self.bolt.pk}), "decks/build_pick.html")
        self.assertTemplateUsed(self.client.get(self.url, {"commander": "nonsense"}), "decks/build_pick.html")

    def test_looking_saves_nothing(self):
        self.assertEqual(self.look().status_code, 200)
        self.assertFalse(Deck.objects.exists())

    def test_cards_are_marked_owned_or_priced_and_stay_in_the_budget(self):
        rock = self.names(self.look())["Test Rock"]
        self.assertEqual(rock["price"], Decimal("4.00"))
        self.assertNotIn("Test Rock", self.names(self.look(upgrade_budget=0)))
        self.own(self.rock)
        self.assertIsNone(self.names(self.look(upgrade_budget=0))["Test Rock"]["price"])

    def test_a_replaced_card_stays_out_until_it_is_allowed_again(self):
        response = self.look(skip=self.rock.pk)
        self.assertNotIn("Test Rock", self.names(response))
        self.assertIn("Test Rock", self.names(self.client.get(response.context["skipped"][0]["undo"])))

    def test_a_bad_choice_is_explained(self):
        self.assertContains(self.look(theme="Nonsense theme"), "No theme called")
        self.assertContains(self.look(upgrade_budget=-5), "Use 0 or more")

    def create(self, **data):
        return self.client.post(self.url, {"commander": self.legend.pk, "target_bracket": 4, "upgrade_budget": "20", "name": "Mine",
                                           "card": [f"{self.rock.pk}:1", f"{self.bolt.pk}:1"], **data}, follow=True)

    def test_owned_cards_go_in_and_the_rest_on_the_wish_list(self):
        self.own(self.bolt)
        self.own(self.legend)
        self.create()
        deck = Deck.objects.get()
        self.assertEqual((deck.name, deck.owner, deck.target_bracket, deck.upgrade_budget), ("Mine", self.user, 4, 20))
        self.assertEqual({(s.card, s.board) for s in deck.slots.all()}, {(self.legend, DeckSlot.Board.COMMANDER), (self.bolt, DeckSlot.Board.MAIN)})
        self.assertEqual([(i.card, i.wishlist.deck) for i in WishItem.objects.all()], [(self.rock, deck)])

    def test_the_cards_to_buy_can_go_in_too(self):
        self.create(everything=1)
        self.assertEqual({s.card for s in Deck.objects.get().slots.all()}, {self.legend, self.rock, self.bolt})
        self.assertEqual({i.card for i in WishItem.objects.all()}, {self.legend, self.rock, self.bolt})

    def test_a_used_name_gets_a_number(self):
        self.create()
        self.create()
        self.assertEqual(sorted(Deck.objects.values_list("name", flat=True)), ["Mine", "Mine 2"])

    def test_creating_needs_a_commander(self):
        self.create(commander=self.bolt.pk)
        self.assertFalse(Deck.objects.exists())
