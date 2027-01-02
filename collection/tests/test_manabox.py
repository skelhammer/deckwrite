from collections import Counter

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from collection import importing, manabox
from collection.models import Deck, ImportBatch, ManaBoxState, OwnedCopy

from .test_decks import DeckTestBase


class MergeTests(DeckTestBase):
    """One card (A) in bins: what ManaBox had, what's here, what ManaBox has now -> what's here after."""

    def check(self, before, here, there, after):
        key = lambda counts: Counter({("p", "NM", "nonfoil", "en", place): n for place, n in counts.items()})  # noqa: E731
        got = manabox.merge(key(before), key(here), key(there))
        self.assertEqual({k[4]: n for k, n in got.items()}, after)

    def test_every_way_a_card_can_change(self):
        for case in [
            ({"bulk": 1}, {"deck": 1}, {"bulk": 1}, {"deck": 1}),  # swapped here, ManaBox hasn't heard
            ({"bulk": 1}, {"deck": 1}, {"deck": 1}, {"deck": 1}),  # and now it has
            ({}, {}, {"bulk": 2}, {"bulk": 2}),  # new scans
            ({"bulk": 1}, {"deck": 1}, {"bulk": 2}, {"bulk": 1, "deck": 1}),  # a second copy scanned
            ({"bulk": 2}, {"bulk": 2}, {"bulk": 1}, {"bulk": 1}),  # sold one
            ({"bulk": 1}, {"deck": 1}, {}, {}),  # sold after a swap here
            ({"bulk": 1}, {"deck": 1}, {"trade": 1}, {"trade": 1}),  # moved in both: still one card
            ({"bulk": 1}, {}, {"trade": 1}, {}),  # removed here, moved there
            ({}, {"bulk": 2}, {"bulk": 2}, {"bulk": 2}),  # this app's file, imported there, comes back
        ]:
            with self.subTest(case=case):
                self.check(*case)


class RoundTripTests(DeckTestBase):
    HEADER = "Binder Name,Binder Type,Name,Set code,Quantity,Added"
    OLD, NEW = "2026-01-01T00:00:00Z", "2026-02-01T00:00:00Z"

    def bring_in(self, *rows, **data):
        text = "\n".join([self.HEADER, *(",".join(map(str, r)) for r in rows)])
        self.client.post(reverse("collection:import"), {"file": SimpleUploadedFile("x.csv", text.encode())})
        batch = ImportBatch.objects.filter(status="pending").latest("pk")
        page = self.client.get(reverse("collection:import_preview", args=[batch.pk]))
        ticks = {f"deck_{b['index']}": "1" for b in page.context["binder_rows"] if b["checked"]}
        self.client.post(reverse("collection:import_preview", args=[batch.pk]),
                         {"remove": "1", "action": "apply", "scope": page.context["plan"].scope, **ticks, **data})
        return page

    def setUp(self):
        super().setUp()
        self.first = [("Box", "deck", "Test Rock", "TST", 1, self.OLD), ("Bulk", "binder", "Test Bolt", "TST", 1, self.OLD)]
        self.bring_in(*self.first)
        self.box = Deck.objects.get(source_binder="Box")

    def places(self):
        return {(c.location, c.printing.card.name): c.quantity for c in OwnedCopy.objects.select_related("printing__card")}

    def cards(self):
        return {s.card.name: s.quantity for s in self.box.slots.select_related("card")}

    def swap(self):
        self.client.post(reverse("decks:swap_make", args=[self.box.pk]), {"out": self.rock.pk, "card": self.bolt.pk})

    def test_swap_moves_the_cards_and_survives_the_next_import(self):
        self.swap()
        swapped = {("Box", "Test Bolt"): 1, ("Bulk", "Test Rock"): 1}
        self.assertEqual((self.places(), self.cards()), (swapped, {"Test Bolt": 1}))
        page = self.bring_in(*self.first)
        self.assertEqual(page.context["plan"].scope, importing.SCOPE_SYNC)
        self.assertEqual((self.places(), self.cards()), (swapped, {"Test Bolt": 1}))

    def test_going_back_in_history_moves_the_cards_back(self):
        self.swap()
        self.client.post(reverse("decks:version_restore", args=[self.box.pk, self.box.versions.last().pk]))
        self.assertEqual(self.places(), {("Box", "Test Rock"): 1, ("Bulk", "Test Bolt"): 1})

    def test_changes_go_to_manabox_and_come_back_without_doubling(self):
        self.swap()
        page = self.client.get(reverse("collection:to_manabox"))
        self.assertEqual([(c.name, c.add_count, c.take_count) for c in page.context["changes"]], [("Box", 1, 1), ("Bulk", 1, 1)])
        text = self.client.get(reverse("collection:to_manabox_file"), {"binder": "Box"}).content.decode()
        self.assertIn("Test Bolt", text)
        self.assertNotIn("Test Rock", text)
        self.client.post(reverse("collection:to_manabox_done"), {"binder": "Box"})
        self.assertEqual([c.name for c in self.client.get(reverse("collection:to_manabox")).context["changes"]], ["Bulk"])
        # ManaBox dates what it imported as new.
        self.bring_in(("Box", "deck", "Test Bolt", "TST", 1, self.NEW), ("Bulk", "binder", "Test Rock", "TST", 1, self.NEW))
        self.assertEqual(self.places(), {("Box", "Test Bolt"): 1, ("Bulk", "Test Rock"): 1})
        self.assertEqual(self.cards(), {"Test Bolt": 1})
        self.assertContains(self.client.get(reverse("collection:to_manabox")), "ManaBox is up to date")

    def test_moves_and_removals_in_manabox_reach_the_deck(self):
        self.bring_in(("Box", "deck", "Test Bolt", "TST", 1, self.OLD), ("Bulk", "binder", "Day Side // Night Side", "TST", 1, self.NEW))
        self.assertEqual(self.cards(), {"Test Bolt": 1})
        self.assertNotIn("Test Rock", {name for _, name in self.places()})

    def test_renamed_deck_is_still_the_same_binder(self):
        self.client.post(reverse("decks:settings", args=[self.box.pk]), {"name": "Vampires", "format": self.commander.pk})
        self.bring_in(*self.first, ("Box", "deck", "Test Bolt", "TST", 1, self.NEW))
        self.assertEqual(Deck.objects.count(), 1)
        self.assertEqual(self.places(), {("Vampires", "Test Rock"): 1, ("Vampires", "Test Bolt"): 1, ("Bulk", "Test Bolt"): 1})
        self.assertEqual(self.client.get(reverse("collection:to_manabox")).context["changes"], [])

    def test_rename_from_before_names_were_kept_is_spotted(self):
        ManaBoxState.objects.all().delete()
        OwnedCopy.objects.filter(location="Box").update(location="Vampires")
        Deck.objects.filter(pk=self.box.pk).update(name="Vampires", source_binder="Vampires")
        self.assertEqual(manabox.get(self.user).names, {"Box": "Vampires"})

    def test_one_binders_file_leaves_the_others_alone(self):
        self.bring_in(("Bulk", "binder", "Test Bolt", "TST", 3, self.NEW))
        self.assertEqual(self.places(), {("Box", "Test Rock"): 1, ("Bulk", "Test Bolt"): 3})
        self.assertEqual(self.client.get(reverse("collection:to_manabox")).context["changes"], [])

    def test_scanning_a_card_the_deck_was_waiting_for(self):
        self.client.post(reverse("decks:slot_add", args=[self.box.pk]), {"name": "Day Side // Night Side", "quantity": 1, "board": "main"})
        self.bring_in(*self.first, ("Box", "deck", "Day Side // Night Side", "TST", 1, self.NEW))
        self.assertEqual(self.cards(), {"Test Rock": 1, "Day Side // Night Side": 1})

    def test_starting_over_forgets_manabox(self):
        self.client.post(reverse("collection:reset"), {"no_backup": "1", "confirm": "DELETE"})
        self.assertIsNone(manabox.get(self.user))
