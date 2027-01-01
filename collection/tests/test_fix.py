import time
from decimal import Decimal
from unittest import mock

from django.urls import reverse

from cards.models import Printing
from collection import wishlists
from collection.models import Deck, DeckSlot

from .test_decks import DeckTestBase
from .test_plan import edhrec_page


class FixTests(DeckTestBase):
    """The Upgrade page's gaps, and putting one card in a deck in place of another."""

    def setUp(self):
        super().setUp()
        self.built = self.deck("Fix", self.bolt)
        DeckSlot.objects.create(deck=self.built, card=self.legend, board=DeckSlot.Board.COMMANDER)
        Deck.objects.filter(pk=self.built.pk).update(target_bracket=3)  # Test Rock is a Game Changer
        Printing.objects.filter(card=self.rock).update(price_retail=Decimal("4.00"))
        patcher = mock.patch("collection.edhrec.fetch", return_value=(edhrec_page(("Test Rock", 90)), time.time()))
        patcher.start()
        self.addCleanup(patcher.stop)

    def url(self, name):
        return reverse(f"decks:{name}", args=[self.built.pk])

    def main(self):
        return set(self.built.slots.filter(board=DeckSlot.Board.MAIN).values_list("card__name", flat=True))

    def test_gaps_biggest_first_with_cards_that_fix_them(self):
        page = self.client.get(self.url("plan"), {"cards": "buy"})
        gaps = page.context["gaps"]
        self.assertEqual(gaps[0]["key"], "lands")
        self.assertEqual([g["missing"] for g in gaps], sorted((g["missing"] for g in gaps), reverse=True))
        self.assertContains(page, "?gap=ramp")
        page = self.client.get(self.url("plan"), {"gap": "ramp"})
        self.assertIn(self.rock, [r["card"] for r in page.context["rows"]])
        self.assertContains(page, f"{self.url('swap')}?card={self.rock.pk}")
        self.assertNotIn("gap", self.client.get(self.url("plan"), {"gap": "nonsense"}).context)

    def test_only_spare_cards_unless_asked(self):
        ramp = {"gap": "ramp"}
        self.assertEqual(self.client.get(self.url("plan"), ramp).context["rows"], [])
        self.own(self.rock)
        rows = self.client.get(self.url("plan"), ramp).context["rows"]
        self.assertEqual([(r["card"], r["spare"]) for r in rows], [(self.rock, "you have a spare")])

    def test_the_swaps_say_which_gap_they_fill(self):
        self.own(self.rock)
        swaps = self.client.get(self.url("plan")).context["swaps"]
        self.assertEqual(next(s.fills for s in swaps if s.add == self.rock), "Ramp")

    def test_a_card_can_just_be_taken_out(self):
        self.client.post(self.url("swap_make"), {"card": "", "out": self.bolt.pk})
        self.assertEqual(self.main(), set())

    def test_the_old_owned_cards_page_leads_here(self):
        self.assertRedirects(self.client.get(self.url("upgrades")), self.url("plan") + "?cards=own")

    def test_the_pop_up_suggests_cuts(self):
        page = self.client.get(self.url("swap"), {"card": self.rock.pk, "next": self.url("popular"), "popup": 1})
        self.assertEqual([c for c, _ in page.context["cuts"]], [self.bolt])
        self.assertNotContains(page, "<html")
        self.assertContains(page, self.url("popular"))
        self.assertContains(self.client.get(self.url("swap"), {"card": self.rock.pk}), "<html")
        self.assertTrue(self.client.get(self.url("swap"), {"card": self.bolt.pk}).context["already"])
        self.assertEqual(self.client.get(self.url("swap"), {"card": "nonsense"}).status_code, 404)

    def test_a_swap_changes_the_deck_and_can_be_undone(self):
        r = self.client.post(self.url("swap_make"), {"card": self.rock.pk, "out": self.bolt.pk, "next": self.url("plan")})
        self.assertRedirects(r, self.url("plan"))
        self.assertEqual(self.main(), {"Test Rock"})
        self.assertEqual(self.built.versions.first().label, "Before adding Test Rock")
        # The card to take out is gone now: nothing changes.
        self.client.post(self.url("swap_make"), {"card": self.rock.pk, "out": self.bolt.pk})
        self.assertEqual(self.main(), {"Test Rock"})

    def test_an_owned_card_leaves_the_wish_list(self):
        wl = wishlists.deck_list(self.built)
        wishlists.add(wl, self.rock, 1)
        self.assertContains(self.client.get(self.url("wishlist")), "Put in deck")
        self.client.post(self.url("swap_make"), {"card": self.rock.pk})
        self.assertEqual(wl.items.count(), 1)  # still to buy
        self.built.slots.filter(card=self.rock).delete()
        self.own(self.rock)
        self.client.post(self.url("swap_make"), {"card": self.rock.pk})
        self.assertEqual((wl.items.count(), self.main()), (0, {"Test Rock", "Test Bolt"}))

    def test_only_your_own_decks(self):
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(self.url("plan")).status_code, 404)
        self.assertEqual(self.client.post(self.url("swap_make"), {"card": self.rock.pk}).status_code, 404)
