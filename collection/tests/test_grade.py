from types import SimpleNamespace
from unittest.mock import patch

from django.urls import reverse

from collection.grade import grade
from collection.models import DeckSlot
from collection.synergy import synergy

from .test_decks import DeckTestBase


def job(key, label, count, low, high):
    return {"key": key, "label": label, "count": count, "low": low, "high": high}


GOOD_JOBS = [job("lands", "Lands", 37, 36, 38), job("ramp", "Ramp", 11, 10, 12), job("draw", "Card draw", 10, 10, 12),
             job("removal", "Removal", 9, 8, 12), job("wipes", "Board wipes", 3, 2, 4), job("protection", "Protection", 4, 3, 6)]
GOOD_ANSWERS = [job(k, k.title(), 3, 3, None) for k in ("Artifact", "Enchantment", "Planeswalker")]
GOOD_MANA = {"lands": 37, "target": 37, "avg": 3.0, "castable": 1.0, "tapped": ["A"], "colors": [{"color": "G", "lands": 30, "others": 2, "need": 26}]}


class GradeTests(DeckTestBase):
    def legal_check(self, legal=True, problems=()):
        return SimpleNamespace(legal=legal, problems=list(problems))

    def test_a_well_built_deck_scores_s(self):
        deck = self.deck("Good")
        deck.target_bracket = 3
        result = grade(deck, self.legal_check(), GOOD_JOBS, GOOD_ANSWERS, GOOD_MANA)
        self.assertEqual((result["letter"], result["score"]), ("S", 100))

    def test_no_target_bracket_costs_nothing(self):
        result = grade(self.deck("Open"), self.legal_check(), GOOD_JOBS, GOOD_ANSWERS, GOOD_MANA)
        self.assertEqual(result["score"], 100)
        self.assertNotIn("bracket", {p["key"] for p in result["parts"]})

    def test_ramp_softens_a_low_land_count(self):
        deck = self.deck("Ramp")

        def lands(ramp):
            jobs = [dict(j, count=ramp) if j["key"] == "ramp" else j for j in GOOD_JOBS]
            parts = grade(deck, self.legal_check(), jobs, GOOD_ANSWERS, dict(GOOD_MANA, lands=28))["parts"]
            return next(p["points"] for p in parts if p["key"] == "lands")

        self.assertGreater(lands(11), 0)
        self.assertGreater(lands(18), lands(11))

    def test_synergy_scores_theme_and_commander(self):
        deck = self.deck("Together", self.bolt, self.rock)
        self.assertIsNone(synergy(deck, list(deck.slots.select_related("card"))))  # no commander yet
        DeckSlot.objects.create(deck=deck, card=self.legend, board=DeckSlot.Board.COMMANDER)
        slots = list(deck.slots.select_related("card"))
        with patch("collection.synergy._saved", return_value=None):
            alone = synergy(deck, slots)
        self.assertEqual((alone["complete"], alone["letter"]), (False, ""))
        self.assertEqual({p["key"] for p in alone["parts"]}, {"theme", "wins"})
        rows = {c.name.split(" // ")[0].lower(): {"share": 50, "synergy": 20} for c in (self.bolt, self.rock)}
        with patch("collection.synergy._saved", return_value=rows):
            known = synergy(deck, slots)
        self.assertEqual(next(p for p in known["parts"] if p["key"] == "commander")["points"], 45)

    def test_gaps_lower_the_grade_and_are_named(self):
        deck = self.deck("Thin")
        jobs = [dict(j, count=2) if j["key"] in ("ramp", "draw") else j for j in GOOD_JOBS]
        mana = dict(GOOD_MANA, lands=26)
        result = grade(deck, self.legal_check(), jobs, GOOD_ANSWERS, mana)
        self.assertLess(result["score"], 75)
        self.assertEqual({p["key"] for p in result["weakest"]}, {"lands", "ramp", "draw"})

    def test_not_legal_is_f_and_page_shows_grade(self):
        deck = self.deck("Illegal")
        result = grade(deck, self.legal_check(legal=False), GOOD_JOBS, GOOD_ANSWERS, GOOD_MANA)
        self.assertEqual(result["letter"], "F")
        DeckSlot.objects.create(deck=deck, card=self.bolt)
        self.assertContains(self.client.get(reverse("decks:view", args=[deck.pk])), 'aria-label="Grade F')
