from django.urls import reverse

from collection import wishlists
from collection.importing import ImportRow
from collection.models import DeckSlot, OwnedCopy, WishItem, WishList

from .test_decks import DeckTestBase


class WishListTests(DeckTestBase):
    def test_add_by_name_step_and_price(self):
        wl = wishlists.get_list(self.user, "Wants")
        self.client.post(reverse("collection:wishlist_add", args=[wl.pk]), {"name": "Test Bolt", "quantity": 2})
        self.client.post(reverse("collection:wishlist_add", args=[wl.pk]), {"name": "test bolt"})
        item = wl.items.get()
        self.assertEqual((item.card, item.quantity), (self.bolt, 3))
        page = self.client.get(reverse("collection:wishlist", args=[wl.pk]))
        self.assertEqual(page.context["total"], 3 * page.context["items"][0].price)
        self.client.post(reverse("collection:wishitem_step", args=[item.pk]), {"delta": -3})
        self.assertFalse(wl.items.exists())

    def test_got_it_moves_into_a_binder(self):
        wl = wishlists.get_list(self.user, "Wants")
        item = wishlists.add(wl, self.rock, 2)
        self.client.post(reverse("collection:wishitem_got", args=[item.pk]), {"to": "__new__", "to_new": "Trade box"})
        self.assertFalse(WishItem.objects.exists())
        copy = OwnedCopy.objects.get(owner=self.user)
        self.assertEqual((copy.printing.card, copy.quantity, copy.location), (self.rock, 2, "Trade box"))

    def test_deck_buy_list(self):
        deck = self.deck("Needs", self.bolt, self.rock)
        self.own(self.rock)
        self.client.post(reverse("collection:wishlist_from_deck", args=[deck.pk]))
        wl = WishList.objects.get(owner=self.user)
        self.assertEqual(wl.name, "Needs: to buy")
        self.assertEqual([(i.card, i.quantity) for i in wl.items.all()], [(self.bolt, 1)])

    def test_card_page_adds_to_a_list(self):
        self.client.post(reverse("collection:wishlist_add_any"), {"card": str(self.bolt.pk), "list": "Birthday", "next": "/"})
        self.assertEqual(WishList.objects.get(owner=self.user).name, "Birthday")

    def test_import_wish_binders(self):
        p = self.bolt.default_printing
        rows = [ImportRow(line=1, name="Test Bolt", binder="Wants", owned=False, quantity=2, printing_id=str(p.pk), finish="foil"),
                ImportRow(line=2, name="Test Bolt", binder="Box", owned=True, printing_id=str(p.pk))]
        wishlists.import_rows(self.user, rows)
        item = WishItem.objects.get()
        self.assertEqual((item.wishlist.name, item.quantity, item.foil), ("Wants", 2, True))

    def test_lists_are_private(self):
        theirs = wishlists.get_list(self.other, "Theirs")
        self.assertEqual(self.client.get(reverse("collection:wishlist", args=[theirs.pk])).status_code, 404)
        self.assertNotContains(self.client.get(reverse("collection:wishlists")), "Theirs")

    def heart(self, card, deck=0, on=1):
        return self.client.post(reverse("collection:heart"), {"card": str(card.pk), "deck": deck, "on": on})

    def test_heart_puts_a_card_on_the_decks_list_and_takes_it_off(self):
        deck = self.deck("Spiders", self.rock)
        self.assertEqual(self.heart(self.bolt, deck.pk).json()["on"], True)
        self.heart(self.bolt, deck.pk)  # twice is still one
        self.assertEqual([(i.card, i.quantity) for i in deck.wishlist.items.all()], [(self.bolt, 1)])
        self.assertEqual(self.client.get(reverse("collection:hearts")).json()["on"], {str(self.bolt.pk): [deck.pk]})
        self.assertContains(self.client.get(reverse("decks:wishlist", args=[deck.pk])), "Test Bolt")
        self.assertRedirects(self.client.get(reverse("collection:wishlist", args=[deck.wishlist.pk])), reverse("decks:wishlist", args=[deck.pk]))
        self.heart(self.bolt, deck.pk, on=0)
        self.assertFalse(deck.wishlist.items.exists())

    def test_heart_without_a_deck_and_for_someone_elses(self):
        self.heart(self.bolt)
        self.assertEqual(WishList.objects.get().name, "Wish list")
        self.assertEqual(self.client.get(reverse("collection:hearts")).json()["on"], {str(self.bolt.pk): [0]})
        deck = self.deck("Spiders")
        deck.owner = self.other
        deck.save()
        self.assertEqual(self.heart(self.bolt, deck.pk).status_code, 404)
        self.assertEqual(self.client.get(reverse("decks:wishlist", args=[deck.pk])).status_code, 404)

    def test_deck_list_takes_over_the_plans_old_list_and_outlives_the_deck(self):
        old = wishlists.get_list(self.user, "Spiders: upgrades")
        wishlists.add(old, self.bolt)
        deck = self.deck("Spiders")
        self.assertEqual(wishlists.deck_list(deck), old)
        ants = self.deck("Ants")
        first = wishlists.deck_list(ants)
        ants.name = "Beetles"
        ants.save()
        self.assertEqual(WishList.objects.get(pk=first.pk).title, "Beetles: wish list")
        self.assertNotEqual(wishlists.deck_list(self.deck("Ants")), first)  # the name is taken, not the list
        deck.delete()
        self.assertTrue(WishList.objects.filter(pk=old.pk, deck=None).exists())

    def test_adding_by_name_on_the_decks_tab(self):
        deck = self.deck("Spiders")
        self.assertContains(self.client.get(reverse("decks:wishlist", args=[deck.pk])), "Nothing on this list yet")
        r = self.client.post(reverse("collection:wishlist_add_any"), {"deck": deck.pk, "name": "Test Bolt"}, follow=True)
        self.assertEqual(r.redirect_chain[-1][0], reverse("decks:wishlist", args=[deck.pk]))
        self.assertEqual(deck.wishlist.items.get().card, self.bolt)

    def test_taking_a_card_off_and_clearing_the_decks_list(self):
        deck = self.deck("Spiders")
        wl = wishlists.deck_list(deck)
        item = wishlists.add(wl, self.bolt, 3)
        wishlists.add(wl, self.rock, 1)
        tab = reverse("decks:wishlist", args=[deck.pk])
        self.assertContains(self.client.get(tab), 'name="delta" value="-3"')
        r = self.client.post(reverse("collection:wishitem_step", args=[item.pk]), {"delta": -3}, follow=True)
        self.assertContains(r, "Took Test Bolt off")
        self.assertEqual(wl.items.get().card, self.rock)
        r = self.client.post(reverse("collection:wishlist_delete", args=[wl.pk]), follow=True)
        self.assertEqual(r.redirect_chain[-1][0], tab)
        self.assertContains(r, "Nothing on this list yet")
        self.assertFalse(WishItem.objects.exists())
