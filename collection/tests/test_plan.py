import gzip
import json
import tempfile
import time
import uuid
from collections import Counter
from decimal import Decimal
from pathlib import Path
from unittest import mock

import httpx
from django.test import SimpleTestCase, override_settings
from django.urls import reverse

from cards.combos import import_combos, read_variants
from cards.models import Card, Combo, ComboCard, Printing
from collection import combos, edhrec, planner, themes
from collection.models import Deck, DeckSlot, DeckVersion, WishItem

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
        self.assertTrue(Combo.objects.get().two_card)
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

    def test_a_piece_that_can_be_any_card_is_not_one_card_away(self):
        need = [{"template": {"name": "Sacrifice Outlet"}, "quantity": 1}]
        self.load(variant("near", [self.bolt.pk, self.rock.pk], identity="", requires=need), variant("have", [self.bolt.pk], identity="", requires=need))
        deck = self.commander_deck(self.bolt)
        response = self.client.get(reverse("decks:combos", args=[deck.pk]))
        self.assertEqual((response.context["have"], response.context["near"]), ([], []))
        self.assertEqual([n["card"] for n in response.context["maybe"]], [self.rock])
        self.assertEqual([f.combo.pk for f in response.context["have_maybe"]], ["have"])
        self.assertContains(response, "any Sacrifice Outlet")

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
        Deck.objects.filter(pk=self.built.pk).update(target_bracket=3)  # Test Rock is a Game Changer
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

    def test_without_a_target_the_deck_stays_in_its_bracket(self):
        Deck.objects.filter(pk=self.built.pk).update(target_bracket=None)
        plan = self.plan()
        self.assertEqual(plan.bracket, 2)
        self.assertNotIn(self.rock, self.adds(plan))

    def test_a_spare_copy_is_free(self):
        self.own(self.rock)
        plan = self.plan(budget=0)
        swap = next(s for s in plan.swaps if s.add == self.rock)
        self.assertEqual((swap.price, swap.owned, swap.buy), (0, "spare", False))

    def test_colors_tags_and_limits(self):
        Card.objects.filter(pk=self.legend.pk).update(color_identity=["R", "G"])
        Card.objects.filter(pk=self.rock.pk).update(color_identity=["G"])
        self.assertIn(self.rock, self.adds(self.plan()))
        self.assertNotIn(self.rock, self.adds(self.plan(tune={"colors": ["R"]})))
        self.assertIn(self.rock, self.adds(self.plan(tune={"colors": ["W"]})))  # the commander can't play white
        self.assertNotIn(self.rock, self.adds(self.plan(tune={"avoid": ["Ramp"]})))
        self.assertNotIn(self.rock, self.adds(self.plan(tune={"top_cost": 0})))
        swap = next(s for s in self.plan(tune={"want": ["Ramp"]}).swaps if s.add == self.rock)
        self.assertIn("you asked for more: ramp", swap.why_add)

    def test_the_page_keeps_the_choices(self):
        Card.objects.filter(pk=self.legend.pk).update(color_identity=[])
        url = reverse("decks:plan", args=[self.built.pk])
        data = {"upgrade_budget": "20", "per_card_cap": "", "target_bracket": "3"}
        page = self.client.post(url, {**data, "colors": ["W", "B"], "want": "ramp", "avoid": "Tutors", "most_swaps": "5", "top_cost": ""}, follow=True)
        self.built.refresh_from_db()
        self.assertEqual(self.built.plan_options, {"colors": ["W", "B"], "want": ["Ramp"], "avoid": ["Tutors"], "most_swaps": 5})
        self.assertContains(page, "play white or black")
        self.assertContains(self.client.post(url, {**data, "want": "zzz"}, follow=True), "No tag called")
        self.assertContains(self.client.post(url, {**data, "most_swaps": "0"}, follow=True), "Most swaps")
        self.client.post(url, {"reset": "1"})
        self.built.refresh_from_db()
        self.assertEqual((self.built.plan_options, self.built.upgrade_budget), ({}, Decimal(20)))

    def test_commanders_of_the_picked_colors(self):
        def legend(name, colors):
            return Card.objects.create(oracle_id=uuid.uuid4(), name=name, type_line="Legendary Creature — Human", color_identity=colors,
                                       legalities={"commander": "legal"}, edhrec_rank=1)
        pair = legend("Pair", ["B", "W"])
        legend("Single", ["W"])
        legend("Triple", ["B", "R", "W"])
        self.assertEqual([i["card"] for i in planner.commander_ideas(self.built, [], [], ["W", "B"])], [pair])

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
        self.assertNotContains(self.client.get(reverse("decks:upgrades", args=[self.built.pk])), "Test Rock")  # only cards you own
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


class JudgementTests(SimpleTestCase):
    """What the planner never does, whatever the scores say."""

    def setUp(self):
        self.plan = object.__new__(planner.Planner)
        self.tutor, self.filler, self.good, self.ramp = (Card(pk=uuid.uuid4(), name=n, type_line="Sorcery", mana_value=2) for n in ("Tutor", "Filler", "Good", "Ramp"))
        self.plan.roles = {self.tutor.pk: {"tutors", "any-tutor"}, self.ramp.pk: {"ramp"}}
        self.plan.protected, self.plan.targets, self.plan.count = set(), {"ramp": (8, 12)}, Counter()
        self.plan.fit = {self.filler.pk: 10, self.good.pk: 60, self.ramp.pk: 25}

    def test_a_tutor_for_any_card_is_never_cut(self):
        self.plan.spells = {c.pk: c for c in (self.tutor, self.filler)}
        self.assertEqual(self.plan._cuttable(), [self.filler])

    def test_weak_cards_are_not_suggested_to_fill_the_plan(self):
        self.plan.options = {c.pk: c for c in (self.filler, self.good, self.ramp)}
        self.assertEqual(self.plan._worth_adding(), [self.good, self.ramp])
        self.plan.count["ramp"] = 8  # no longer short of it
        self.assertEqual(self.plan._worth_adding(), [self.good])


class PairingTests(SimpleTestCase):
    """Cards coming in stand across from similar cards going out."""

    def test_like_for_like(self):
        def card(name, type_line, mv=0):
            return Card(pk=uuid.uuid4(), name=name, type_line=type_line, mana_value=mv)

        bear, wolf = card("Bear", "Creature — Bear", 2), card("Wolf", "Creature — Wolf", 2)
        bolt, zap = card("Bolt", "Instant", 1), card("Zap", "Sorcery", 2)
        tower, signet = card("Tower", "Land"), card("Signet", "Artifact", 2)
        plan = object.__new__(planner.Planner)
        plan.roles = {bolt.pk: {"removal"}, zap.pk: {"removal"}, bear.pk: set(), signet.pk: set()}
        plan.swaps = [planner.Swap(tower, bear, why_cut=["bear"]), planner.Swap(wolf, bolt, why_cut=["bolt"]), planner.Swap(zap, signet, why_cut=["signet"])]
        plan._pair_up()
        self.assertEqual([(s.cut.name, s.add.name, s.why_cut) for s in plan.swaps if s.group == "same"],
                         [("Bear", "Wolf", ["bear"]), ("Bolt", "Zap", ["bolt"])])
        self.assertEqual([(s.cut.name, s.add.name) for s in plan.swaps if s.group == "more"], [("Signet", "Tower")])
        self.assertEqual(list(dict.fromkeys(s.group for s in plan.swaps)), ["same", "more"])


class ThemeTests(DeckTestBase):
    def setUp(self):
        super().setUp()
        self.built = self.deck("Plan", self.bolt)
        DeckSlot.objects.create(deck=self.built, card=self.legend, board=DeckSlot.Board.COMMANDER)
        page = {**edhrec_page(("Test Bolt", 10)), "panels": {"taglinks": [{"value": "Mill", "slug": "mill", "count": 7}]}}
        for name, value in (("fetch", (page, 0)), ("fetch_tag", (edhrec_page(("Test Rock", 80)), 0)), ("fetch_theme", edhrec.LookupFailed("none"))):
            patcher = mock.patch(f"collection.edhrec.{name}", **({"side_effect": value} if isinstance(value, Exception) else {"return_value": value}))
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch("collection.themes.known", return_value={"mill": ("Mill", "mill"), "elves": ("Elves", "elves")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.url = reverse("decks:plan", args=[self.built.pk])

    def save(self, **data):
        response = self.client.post(self.url, {"upgrade_budget": "", "per_card_cap": "", "target_bracket": "", **data}, follow=True)
        self.built.refresh_from_db()
        return response

    def other_commander(self):
        return Card.objects.create(oracle_id=uuid.uuid4(), name="Greta, Test Elf", type_line="Legendary Creature — Elf", color_identity=["G"],
                                   colors=["G"], mana_value=2, legalities={"commander": "legal"})

    def test_plurals(self):
        self.assertEqual([themes.plural(t) for t in ("Vampire", "Elf", "Faerie", "Ally", "Fungus", "Sphinx")],
                         ["Vampires", "Elves", "Faeries", "Allies", "Fungi", "Sphinxes"])

    def test_finds_themes_and_creature_types(self):
        self.other_commander()
        self.assertEqual(themes.find("  MILL ").slug, "mill")
        self.assertEqual((themes.find("elf").name, themes.find("Elves").tribe), ("Elves", "Elf"))
        self.assertIsNone(themes.find("no such thing"))
        self.assertIsNone(themes.find(""))

    def test_a_chosen_theme_uses_its_own_popular_cards(self):
        response = self.save(theme="mill")
        self.assertEqual(self.built.plan_theme, "Mill")
        self.assertContains(response, "Building toward Mill")
        plan = planner.Planner(self.built, 50, chosen=themes.find_all("Mill")[0])
        self.assertEqual(plan.rows["test rock"]["source"], "Mill decks")
        self.assertEqual(plan.rows["test bolt"]["weight"], planner.OFF_THEME)

    def test_the_theme_is_a_deck_setting(self):
        url = reverse("decks:settings", args=[self.built.pk])
        self.assertContains(self.client.get(url), 'data-value="Mill"')
        data = {"name": "Plan", "format": self.commander.pk, "target_bracket": "2", "theme": "mill"}
        self.client.post(url, data)
        self.built.refresh_from_db()
        self.assertEqual((self.built.plan_theme, self.built.target_bracket), ("Mill", 2))
        self.assertContains(self.client.get(reverse("decks:view", args=[self.built.pk])), "Mill")
        response = self.client.post(url, {**data, "name": "Renamed", "theme": "zzz"})
        self.assertContains(response, "No theme called")
        self.built.refresh_from_db()
        self.assertEqual((self.built.name, self.built.plan_theme), ("Plan", "Mill"))

    def test_several_themes(self):
        self.other_commander()
        found, unknown = themes.find_all(" mill, elf,, MILL, nope")
        self.assertEqual(([t.name for t in found], unknown), (["Mill", "Elves"], ["nope"]))
        response = self.save(theme="mill, elves")
        self.assertEqual((self.built.plan_theme, self.built.theme_list), ("Mill, Elves", ["Mill", "Elves"]))
        self.assertContains(response, "Building toward Mill + Elves")
        plan = planner.Planner(self.built, 50, chosen=themes.find_all(self.built.plan_theme)[0])
        self.assertEqual(plan.rows["test rock"]["shared"], ["Mill", "Elves"])

    def test_too_many_themes(self):
        many = {n: (n.title(), n) for n in ("a", "b", "c", "d", "e")}
        with mock.patch("collection.themes.known", return_value=many):
            self.assertContains(self.save(theme=", ".join(many)), "Pick up to 4 themes")
        self.assertEqual(self.built.plan_theme, "")

    def test_a_new_deck_can_have_a_theme(self):
        self.client.post(reverse("decks:new"), {"name": "Fresh", "format": self.commander.pk, "theme": "Mill"})
        self.assertEqual(type(self.built).objects.get(name="Fresh").plan_theme, "Mill")

    def test_commanders_in_the_decks_own_colors_come_first(self):
        deck = self.deck("Vampires")
        DeckSlot.objects.create(deck=deck, card=self.legend, board=DeckSlot.Board.COMMANDER)
        Card.objects.filter(pk=self.legend.pk).update(color_identity=["U", "B", "R"])

        def legend(name, colors, rank):
            return Card.objects.create(oracle_id=uuid.uuid4(), name=name, layout="normal", type_line="Legendary Creature — Vampire",
                                       color_identity=colors, legalities={"commander": "legal"}, edhrec_rank=rank)
        few = [legend(f"Two Colors {i}", ["B", "R"], i + 1) for i in range(4)]
        same, liked = legend("Same Colors", ["B", "R", "U"], 9000), legend("Hearted", ["B", "R", "U"], 9999)
        self.client.post(reverse("collection:heart"), {"card": str(liked.pk), "deck": deck.pk, "on": 1})
        with mock.patch("collection.edhrec.fetch_tag", side_effect=edhrec.LookupFailed("offline")):
            ideas = planner.commander_ideas(deck, [themes.Choice("Vampires", "vampires", "Vampire")], [])
        self.assertEqual([i["card"] for i in ideas], [same, liked, *few])  # a heart only marks it
        self.assertEqual([i["card"] for i in ideas if i["wished"]], [liked])

    def test_unknown_theme_or_commander_changes_nothing(self):
        self.assertContains(self.save(theme="zzz"), "No theme called")
        self.assertContains(self.save(commander="zzz"), "No card called")
        self.assertContains(self.save(commander="Test Bolt"), "be the commander of this deck")
        self.assertEqual((self.built.plan_theme, self.built.plan_commander), ("", None))

    def test_trying_a_commander_leaves_the_deck_alone(self):
        greta = self.other_commander()
        response = self.save(commander="greta, test elf")
        self.assertContains(response, "Trying Greta")
        self.assertEqual(self.built.commanders(), [self.legend])
        plan = planner.Planner(self.built, 50, commander=greta).run()
        self.assertIn(self.bolt, [s.cut for s in plan.swaps])  # outside green
        self.assertNotIn(self.bolt.pk, [s.card_id for s in plan.slots_after()])

    def test_making_the_swaps_changes_the_commander(self):
        greta = self.other_commander()
        self.save(commander=greta.name)
        self.client.post(reverse("decks:plan_apply", args=[self.built.pk]), {"do": "swap", "commander": greta.pk, "swap": [f"{self.bolt.pk}|"]})
        built = type(self.built).objects.get(pk=self.built.pk)
        self.assertEqual(([s.card for s in built.slots.all()], built.plan_commander), ([greta], None))

    def test_a_card_that_cannot_lead_is_refused(self):
        self.client.post(reverse("decks:plan_apply", args=[self.built.pk]), {"do": "swap", "commander": self.bolt.pk})
        self.assertEqual(self.built.commanders(), [self.legend])


class EdhrecPageTests(DeckTestBase):
    def test_a_missing_theme_page_is_remembered(self):
        calls = []

        def handler(request):
            calls.append(str(request.url))
            return httpx.Response(403)

        with tempfile.TemporaryDirectory() as tmp, override_settings(DATA_DIR=Path(tmp)):
            for _ in range(2):
                with self.assertRaises(edhrec.LookupFailed):
                    edhrec.fetch_theme(["Testa, the Unifier"], "mill", transport=httpx.MockTransport(handler))
        self.assertEqual(calls, ["https://json.edhrec.com/pages/commanders/testa-the-unifier/mill.json"])


class DeckTabTests(DeckTestBase):
    def test_every_deck_page_has_the_tabs(self):
        deck = self.deck("Tabs", self.bolt)
        DeckSlot.objects.create(deck=deck, card=self.legend, board=DeckSlot.Board.COMMANDER)
        with mock.patch("collection.edhrec.fetch", side_effect=edhrec.LookupFailed("offline")):
            for page, current in (("view", "Cards"), ("plan", "Upgrade"), ("popular", "Upgrade"), ("upgrades", "Upgrade"),
                                  ("combos", "Combos"), ("wishlist", "Wish list"), ("settings", "Settings"), ("history", None), ("edit", None)):
                with self.subTest(page=page):
                    response = self.client.get(reverse(f"decks:{page}", args=[deck.pk]))
                    self.assertContains(response, 'role="tab"', count=8)
                    self.assertContains(response, 'aria-label="Your decks"')
                    self.assertContains(response, "<h1>Tabs</h1>")
                    self.assertContains(response, 'aria-selected="true"', count=1 if current else 0)

    def test_home_shows_each_deck_and_its_weakest_job(self):
        deck = self.deck("Home deck", self.bolt)
        self.deck("Empty deck")
        response = self.client.get(reverse("home"))
        self.assertContains(response, "Home deck")
        self.assertContains(response, "Weakest:")
        self.assertContains(response, "No cards yet")
        self.assertContains(response, reverse("decks:upgrades", args=[deck.pk]))
