from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from collection import importing
from collection.models import Deck, ImportBatch, OwnedCopy

from .test_decks import DeckTestBase


class ReplaceDeckTests(DeckTestBase):
    """A binder in the file replaces a deck the player picks; and starting over."""

    def setUp(self):
        super().setUp()
        self.target = self.deck("My Deck", self.rock)
        self.target.source_binder = "My Deck"
        self.target.notes = "keep me"
        self.target.save()
        self.own(self.rock, location="My Deck")
        self.own(self.rock, qty=2, location="Trades")

    def upload(self, *rows, header="Binder Name,Name,Set code,Quantity,Added"):
        text = "\n".join([header, *rows])
        self.client.post(reverse("collection:import"), {"file": SimpleUploadedFile("x.csv", text.encode())})
        return ImportBatch.objects.filter(status="pending").latest("pk")

    def run_import(self, batch, **data):
        return self.client.post(reverse("collection:import_preview", args=[batch.pk]), {"remove": "1", "action": "apply", **data})

    def cards(self, deck):
        return {s.card.name: s.quantity for s in deck.slots.select_related("card")}

    def places(self):
        return {(c.location, c.printing.card.name): c.quantity for c in OwnedCopy.objects.select_related("printing__card")}

    def test_binder_replaces_the_picked_deck(self):
        batch = self.upload("Mill v2,Test Bolt,TST,3,")
        self.run_import(batch, scope="binders", into_0=self.target.pk)
        self.target.refresh_from_db()
        self.assertEqual(Deck.objects.count(), 1)
        self.assertEqual((self.target.name, self.target.notes), ("My Deck", "keep me"))
        self.assertEqual(self.cards(self.target), {"Test Bolt": 3})
        self.assertEqual(self.places(), {("My Deck", "Test Bolt"): 3, ("Trades", "Test Rock"): 2})
        self.assertEqual(self.target.versions.first().cards[0]["c"], str(self.rock.pk))

    def test_replacing_works_when_only_new_scans_are_imported(self):
        self.run_import(self.upload("Trades,Test Rock,TST,2,2026-01-05T00:00:00Z"), scope="binders")
        batch = self.upload("Mill v2,Test Bolt,TST,1,2026-01-01T00:00:00Z", "Trades,Test Rock,TST,2,2026-01-05T00:00:00Z")
        self.run_import(batch, scope="new", into_0=self.target.pk)
        self.assertEqual(self.cards(self.target), {"Test Bolt": 1})
        self.assertEqual(self.places(), {("My Deck", "Test Bolt"): 1, ("Trades", "Test Rock"): 2})

    def test_choice_is_remembered(self):
        self.run_import(self.upload("Mill v2,Test Bolt,TST,1,"), scope="binders", into_0=self.target.pk)
        batch = self.upload("Mill v2,Test Bolt,TST,2,")
        page = self.client.get(reverse("collection:import_preview", args=[batch.pk]))
        self.assertEqual(page.context["binder_rows"][0]["target"], self.target)

    def test_file_without_binders_replaces_a_deck(self):
        batch = self.upload("Test Bolt,TST,1", header="Name,Set code,Quantity")
        self.run_import(batch, scope="binders", into_0=self.target.pk)
        self.assertEqual(self.cards(self.target), {"Test Bolt": 1})
        self.assertEqual(self.places(), {("My Deck", "Test Bolt"): 1, ("Trades", "Test Rock"): 2})

    def test_file_without_binders_becomes_a_new_deck(self):
        batch = self.upload("Test Bolt,TST,1", header="Name,Set code,Quantity")
        self.run_import(batch, scope="binders", deck_0="1")
        batch.refresh_from_db()
        self.assertEqual(batch.status, "pending")  # it needs a name first
        self.run_import(batch, scope="binders", deck_0="1", location="Fresh")
        self.assertEqual(self.cards(Deck.objects.get(name="Fresh")), {"Test Bolt": 1})

    def test_handmade_deck_never_takes_over_another_binder(self):
        handmade = self.deck("Trades", self.rock)  # no place of its own, and a binder already has its name
        self.run_import(self.upload("Mill v2,Test Bolt,TST,1,"), scope="binders", into_0=handmade.pk)
        handmade.refresh_from_db()
        self.assertEqual(handmade.source_binder, "Trades (2)")
        self.assertEqual(self.places()[("Trades", "Test Rock")], 2)

    def test_two_binders_cannot_replace_one_deck(self):
        batch = self.upload("A,Test Bolt,TST,1,", "B,Test Rock,TST,1,")
        self.run_import(batch, scope="binders", into_0=self.target.pk, into_1=self.target.pk)
        batch.refresh_from_db()
        self.assertEqual(batch.status, "pending")
        self.assertEqual(self.cards(self.target), {"Test Rock": 1})

    def test_unmatched_file_does_not_empty_the_deck(self):
        self.run_import(self.upload("Mill v2,No Such Card,ZZZ,1,"), scope="new", into_0=self.target.pk)
        self.assertEqual(self.cards(self.target), {"Test Rock": 1})
        self.assertEqual(self.places()[("My Deck", "Test Rock")], 1)

    def test_other_players_decks_cannot_be_picked(self):
        theirs = self.deck("Theirs", self.rock, user=self.other)
        self.run_import(self.upload("Mill v2,Test Bolt,TST,1,"), scope="binders", into_0=theirs.pk)
        self.assertEqual(self.cards(theirs), {"Test Rock": 1})

    def test_reset_needs_confirming_and_keeps_decks_unless_ticked(self):
        self.own(self.bolt, user=self.other)
        self.run_import(self.upload("Trades,Test Rock,TST,2,2026-01-05T00:00:00Z"), scope="binders")
        url = reverse("collection:reset")
        self.assertContains(self.client.get(url), "3 cards")
        self.client.post(url, {"confirm": "yes", "decks": "1"})
        self.assertTrue(OwnedCopy.objects.filter(owner=self.user).exists())
        self.client.post(url, {"no_backup": "1", "confirm": "delete"})
        self.assertFalse(OwnedCopy.objects.filter(owner=self.user).exists())
        self.assertIsNone(importing.scan_cutoff(self.user))
        self.assertEqual(self.cards(self.target), {"Test Rock": 1})
        self.assertEqual(OwnedCopy.objects.filter(owner=self.other).count(), 1)
        self.client.post(url, {"no_backup": "1", "confirm": "DELETE", "decks": "1"})
        self.assertFalse(Deck.objects.filter(owner=self.user).exists())
