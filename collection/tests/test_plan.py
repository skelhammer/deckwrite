import gzip
import json
import tempfile
import time
from decimal import Decimal
from pathlib import Path
from unittest import mock

from django.urls import reverse

from cards.combos import import_combos, read_variants
from cards.models import Combo, ComboCard, Printing
from collection import combos, edhrec, planner
from collection.models import DeckSlot, DeckVersion, WishItem

from .test_decks import DeckTestBase


def variant(id, cards, **extra):
    return {"id": id, "status": "OK", "spoiler": False, "identity": "R", "popularity": 5, "description": None,
            "uses": [{"card": {"oracleId": str(c)}, "quantity": 1, "mustBeCommander": False} for c in cards],
            "requires": [], "produces": [{"feature": {"name": "Infinite damage"}}], **extra}


def edhrec_page(*rows):
    return {"container": {"json_dict": {"cardlists": [{"header": "Top Cards", "cardviews": [
        {"name": n, "num_decks": share * 10, "potential_decks": 1000, "synergy": 0.1} for n, share in rows]}]}}}


class ComboTests(DeckTestBase):
    def load(self, *variants, packed=True):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "variants.json.gz"
            text = json.dumps({"timestamp": "x", "variants": list(variants), "aliases": []})
            path.write_bytes(gzip.compress(text.encode()) if packed else text.encode())
            return import_combos(path)

    def commander_deck(self, *cards):
        deck = self.deck("Combo", *cards)
        DeckSlot.objects.create(deck=deck, card=self.legend, board=DeckSlot.Board.COMMANDER)
        return deck

    def test_import_skips_unknown_and_unfinished(self):
        unknown = "00000000-0000-0000-0000-000000000000"
        n = self.load(variant("a", [self.bolt.pk, self.rock.pk]), variant("b", [self.bolt.pk, unknown]),
                      variant("c", [self.bolt.pk], status="E"), variant("d", [self.rock.pk], spoiler=True))
        self.assertEqual((n, list(Combo.objects.values_list("id", flat=True))), (1, ["a"]))
        self.assertTrue(Combo.objects.get().two_card_infinite)
        self.assertEqual(self.load(variant("e", [self.rock.pk]), packed=False), 1)  # replaces the old ones
        self.assertEqual(ComboCard.objects.count(), 1)

    def test_an_empty_or_cut_off_file_keeps_the_old_combos(self):
        self.load(variant("a", [self.bolt.pk]))
        with self.assertRaises(RuntimeError):
            self.load()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.json"
            path.write_text('{"variants": [{"id": "a", "uses": [', encoding="utf-8")
            with self.assertRaises(RuntimeError):
                list(read_variants(path))
        self.assertEqual(Combo.objects.count(), 1)

    def test_in_the_deck_and_one_card_away(self):
        self.load(variant("have", [self.bolt.pk, self.legend.pk], identity=""), variant("near", [self.bolt.pk, self.rock.pk], identity=""),
                  variant("wrong-commander", [self.bolt.pk], identity="", uses=[
                      {"card": {"oracleId": str(self.bolt.pk)}, "quantity": 1, "mustBeCommander": True}]))
        deck = self.commander_deck(self.bolt)
        have, close = combos.find(deck, list(deck.slots.select_related("card")))
        self.assertEqual([f.combo.pk for f in have], ["have"])
        self.assertEqual([(f.combo.pk, f.missing) for f in close], [("near", self.rock)])
        response = self.client.get(reverse("decks:combos", args=[deck.pk]))
        self.assertContains(response, "Add Test Rock")

    def test_the_maybeboard_does_not_count(self):
        self.load(variant("near", [self.bolt.pk, self.rock.pk], identity=""))
        deck = self.commander_deck(self.bolt)
        DeckSlot.all_objects.create(deck=deck, card=self.rock, board=DeckSlot.Board.MAYBE)
        have, close = combos.find(deck, list(DeckSlot.all_objects.filter(deck=deck).select_related("card")))
        self.assertEqual((len(have), len(close)), (0, 1))


class PlanTests(DeckTestBase):
    def setUp(self):
        super().setUp()
        self.built = self.deck("Plan", self.bolt)
        DeckSlot.objects.create(deck=self.built, card=self.legend, board=DeckSlot.Board.COMMANDER)
        Printing.objects.filter(card=self.rock).update(price_retail=Decimal("4.00"))
        page = edhrec_page(("Test Rock", 90))
        patcher = mock.patch("collection.edhrec.fetch", return_value=(page, time.time()))
        self.fetch = patcher.start()
        self.addCleanup(patcher.stop)

    def plan(self, budget=50, **kwargs):
        self.built.refresh_from_db()
        return planner.Planner(self.built, budget, **kwargs).run()

    def adds(self, plan):
        return [s.add for s in plan.swaps if s.add and not s.add.is_basic_land]

    def test_suggests_within_the_budget(self):
        plan = self.plan()
        self.assertIn(self.rock, self.adds(plan))
        self.assertLessEqual(plan.spent, 50)
        self.assertNotIn(self.rock, self.adds(self.plan(budget=3)))
        self.assertNotIn(self.rock, self.adds(self.plan(cap=Decimal(1))))

    def test_a_spare_copy_is_free(self):
        self.own(self.rock)
        plan = self.plan(budget=0)
        swap = next(s for s in plan.swaps if s.add == self.rock)
        self.assertEqual((swap.price, swap.owned, swap.buy), (0, "spare", False))

    def test_marks_are_respected_and_undone(self):
        url = reverse("decks:plan_mark", args=[self.built.pk])
        self.client.post(url, {"what": "skip", "card": self.rock.pk})
        self.assertNotIn(self.rock, self.adds(self.plan()))
        self.client.post(url, {"what": "skip", "card": self.rock.pk})
        self.assertIn(self.rock, self.adds(self.plan()))
        self.client.post(url, {"what": "keep", "card": self.bolt.pk})
        self.assertNotIn(self.bolt, [s.cut for s in self.plan().swaps])

    def test_works_without_edhrec(self):
        self.fetch.side_effect = edhrec.LookupFailed("offline")
        self.assertTrue(self.plan().offline)
        self.assertContains(self.client.get(reverse("decks:plan", args=[self.built.pk])), "EDHREC couldn")

    def test_page_saves_the_budget(self):
        url = reverse("decks:plan", args=[self.built.pk])
        self.assertContains(self.client.get(url), "Test Rock")
        self.client.post(url, {"upgrade_budget": "12.50", "per_card_cap": "", "target_bracket": "2"})
        self.built.refresh_from_db()
        self.assertEqual((self.built.upgrade_budget, self.built.target_bracket), (Decimal("12.50"), 2))
        self.client.post(url, {"upgrade_budget": "-1", "per_card_cap": "", "target_bracket": "2"})
        self.built.refresh_from_db()
        self.assertEqual(self.built.upgrade_budget, Decimal("12.50"))

    def test_making_the_swaps_keeps_the_old_list(self):
        url = reverse("decks:plan_apply", args=[self.built.pk])
        self.client.post(url, {"do": "swap", "swap": [f"{self.bolt.pk}|{self.rock.pk}"]})
        main = self.built.slots.filter(board=DeckSlot.Board.MAIN)
        self.assertEqual([s.card for s in main], [self.rock])
        self.assertTrue(DeckVersion.objects.filter(deck=self.built, label="Before the upgrade plan").exists())
        # Sent twice: the card to cut is gone, so nothing more changes.
        self.client.post(url, {"do": "swap", "swap": [f"{self.bolt.pk}|{self.rock.pk}"]})
        self.assertEqual([(s.card, s.quantity) for s in main.all()], [(self.rock, 1)])

    def test_buys_go_on_a_wish_list_once(self):
        url = reverse("decks:plan_apply", args=[self.built.pk])
        for _ in range(2):
            self.client.post(url, {"do": "wish", "swap": [f"{self.bolt.pk}|{self.rock.pk}"]})
        self.assertEqual([(i.card, i.quantity) for i in WishItem.objects.all()], [(self.rock, 1)])
        self.assertEqual(self.built.slots.count(), 2)

    def test_other_players_cannot_see_or_change_it(self):
        self.client.force_login(self.other)
        for name in ("plan", "combos"):
            self.assertEqual(self.client.get(reverse(f"decks:{name}", args=[self.built.pk])).status_code, 404)
        for name in ("plan", "plan_mark", "plan_apply"):
            self.assertEqual(self.client.post(reverse(f"decks:{name}", args=[self.built.pk]), {}).status_code, 404)
