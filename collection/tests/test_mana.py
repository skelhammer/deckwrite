from django.urls import reverse

from cards.models import Card
from collection import mana
from collection.models import DeckSlot

from .test_decks import DeckTestBase


def land(name, text, type_line="Land"):
    return Card(name=name, type_line=type_line, oracle_text=text, mana_cost="", color_identity=[])


class ManaTests(DeckTestBase):
    def test_what_lands_produce(self):
        deck_colors = ["W", "U", "G"]
        self.assertEqual(mana.produces(land("Shock", "({T}: Add {G} or {W}.)", "Land — Forest Plains"), deck_colors), {"G", "W"})
        self.assertEqual(mana.produces(land("Tower", "{T}: Add one mana of any color in your commander's color identity."), deck_colors), set(deck_colors))
        self.assertEqual(mana.produces(land("Wilds", "{T}, Sacrifice this land: Search your library for a basic land card, put it onto the battlefield tapped."), deck_colors), set(deck_colors))
        self.assertEqual(mana.produces(land("Strand", "{T}, Pay 1 life, Sacrifice this land: Search your library for a Plains or Island card."), deck_colors), {"W", "U"})
        self.assertEqual(mana.produces(land("Waste", "{T}: Add {C}."), deck_colors), set())
        self.assertEqual(mana.produces(land("Off color", "{T}: Add {R}."), deck_colors), set())

    def test_enters_tapped(self):
        self.assertTrue(mana.enters_tapped(land("Gain", "This land enters tapped.\n{T}: Add {B} or {G}.")))
        self.assertFalse(mana.enters_tapped(land("Shock", "As this land enters, you may pay 2 life. If you don't, it enters tapped.")))
        self.assertFalse(mana.enters_tapped(land("Check", "This land enters tapped unless you control a Forest.")))

    def test_cost_needs_and_table(self):
        self.assertEqual(mana.cost_needs(Card(name="x", mana_cost="{2}{U}{U}")), {"U": (2, 2)})
        self.assertEqual(mana.cost_needs(Card(name="x", mana_cost="{X}{G}{W/U}")), {"G": (1, 1)})
        self.assertEqual(mana.sources_needed(2, 2, 99), 26)
        self.assertEqual(mana.sources_needed(9, 1, 99), 14)  # more than 5 other mana uses the 5 column
        self.assertEqual(mana.sources_needed(6, 3, 99), 26)  # no 5-other column for 3 pips: the next lower one

    def test_a_spell_with_a_land_on_its_back_is_part_of_a_land(self):
        def dfc(back, line="Sorcery // Land"):
            return Card(name="x", type_line=line, card_faces=[{"type_line": line.split(" // ")[0]}, {"type_line": "Land", "oracle_text": back}])
        self.assertEqual(mana.land_part(dfc("This land enters tapped.")), 0.38)
        self.assertEqual(mana.land_part(dfc("As this land enters, you may pay 3 life. If you don't, it enters tapped.")), 0.74)
        self.assertEqual(mana.land_part(dfc("This land enters tapped.", "Land // Land")), 0)
        self.assertEqual(mana.land_part(self.bolt), 0)

    def test_the_lands_row_follows_the_deck(self):
        """Karsten: 31.42 + 3.13 x average mana value - 0.28 x cheap draw and ramp, not one range for every deck."""
        checks = {"targets": True, "jobs": [{"key": "lands", "count": 36}]}
        mana.fit_lands(checks, {"target": 40, "lands": 36, "land_status": "low", "avg": 3.1, "cheap": 4, "land_parts": 0, "capped": False})
        self.assertEqual({k: checks["jobs"][0][k] for k in ("low", "high", "status")}, {"low": 39, "high": 41, "status": "is-low"})
        self.assertIn("3.13 × 3.1 average mana value − 0.28 × 4 cheap", checks["jobs"][0]["why"])

    def test_deck_check_counts_and_page(self):
        deck = self.deck("Mana", self.bolt, self.rock)
        DeckSlot.objects.create(deck=deck, card=self.legend, board=DeckSlot.Board.COMMANDER)
        slots = list(deck.slots.select_related("card"))
        result = mana.mana_check(deck, slots, ["W", "U", "B", "G"])
        self.assertEqual(result["lands"], 0)
        self.assertEqual(result["avg"], 1.5)  # Bolt 1 and Rock 2; the commander isn't in the library
        self.assertEqual([r["color"] for r in result["colors"]], ["W", "U", "B", "G"])
        self.assertEqual(result["colors"][0]["hardest"], self.legend)  # Testa's {W}{U}{B}{G}
        page = self.client.get(reverse("decks:view", args=[deck.pk]))
        self.assertContains(page, "Colored sources")
        self.assertContains(page, 'id="oddsData"')
