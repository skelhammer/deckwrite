from django.urls import reverse

from collection import importing
from collection.models import DeckSlot

from .test_decks import DeckTestBase


class PartnerTests(DeckTestBase):
    """Two commanders: Test Bolt (red) and Test Rock (made green here) are partners with each other."""

    def setUp(self):
        super().setUp()
        for card, other, colors in ((self.bolt, self.rock, ["R"]), (self.rock, self.bolt, ["G"])):
            card.type_line = "Legendary Creature"
            card.oracle_text = f"Partner with {other.name} (Reminder.)\nVigilance"
            card.color_identity = colors
            card.save()

    def pick(self, deck, card):
        return self.client.post(reverse("decks:set_commander", args=[deck.pk]), {"slot": deck.slots.get(card=card, board="main").pk}, follow=True)

    def boards(self, deck):
        return {(s.card.name, s.board): s.quantity for s in deck.slots.select_related("card")}

    def test_partner_joins_when_the_colors_need_both(self):
        deck = self.deck("Pair", self.bolt, self.rock)
        self.assertContains(self.pick(deck, self.bolt), "are the commanders")
        self.assertEqual(self.boards(deck), {("Test Bolt", "commander"): 1, ("Test Rock", "commander"): 1})

    def test_second_commander_is_offered_and_spare_copies_leave(self):
        deck = self.deck("Pair", self.rock)
        DeckSlot.objects.create(deck=deck, card=self.bolt, board=DeckSlot.Board.COMMANDER)
        DeckSlot.objects.create(deck=deck, card=self.bolt, board=DeckSlot.Board.MAIN)
        self.assertContains(self.client.get(reverse("decks:view", args=[deck.pk])), "Add a second commander?")
        page = self.pick(deck, self.rock)
        self.assertContains(page, "1 spare copy left the deck list")
        self.assertNotContains(page, "Add a second commander?")
        self.assertEqual(self.boards(deck), {("Test Bolt", "commander"): 1, ("Test Rock", "commander"): 1})
        self.assertEqual(page.context["identity"], ["R", "G"])

    def test_not_offered_to_a_commander_without_partner(self):
        self.legend.oracle_text = "Flying"
        self.legend.save()
        deck = self.deck("Solo", self.bolt)
        DeckSlot.objects.create(deck=deck, card=self.legend, board=DeckSlot.Board.COMMANDER)
        self.assertNotContains(self.client.get(reverse("decks:view", args=[deck.pk])), "Add a second commander?")

    def test_no_third_commander(self):
        deck = self.deck("Pair", self.bolt, self.rock, board=DeckSlot.Board.COMMANDER)
        DeckSlot.objects.create(deck=deck, card=self.legend)
        self.assertContains(self.pick(deck, self.legend), "already has two commanders")
        self.assertEqual(deck.slots.filter(board="commander").count(), 2)

    def test_import_keeps_both_and_adds_a_needed_partner(self):
        cards = {str(self.bolt.pk): (2, 0, None), str(self.rock.pk): (1, 0, None)}
        deck = importing.sync_deck_from_binder(self.user, "Pair", cards, self.commander)
        self.assertEqual(len(deck.commanders()), 0)  # two could lead, so the player picks
        self.pick(deck, self.bolt)
        for _ in range(2):
            deck = importing.sync_deck_from_binder(self.user, "Pair", cards, self.commander)
            self.assertEqual(self.boards(deck), {("Test Bolt", "commander"): 1, ("Test Rock", "commander"): 1})
