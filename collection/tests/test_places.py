from django.urls import reverse

from collection.models import Deck, OwnedCopy

from .test_decks import DeckTestBase


class DeckPlaceTests(DeckTestBase):
    """A deck made from a binder: its cards' place in the collection is the deck, and shares its name."""

    def setUp(self):
        super().setUp()
        self.own(self.bolt, location="Made Up Deck")
        self.own(self.rock, location="Trade binder")
        self.linked = self.deck("Made Up Deck", self.bolt)
        self.linked.source_binder = "Made Up Deck"
        self.linked.save()

    def rename_deck(self, name):
        return self.client.post(reverse("decks:settings", args=[self.linked.pk]), {"name": name, "format": self.commander.pk})

    def test_renaming_the_deck_renames_its_place(self):
        self.rename_deck("Renamed Deck")
        self.linked.refresh_from_db()
        self.assertEqual(self.linked.source_binder, "Renamed Deck")
        self.assertEqual(OwnedCopy.objects.get(printing__card=self.bolt).location, "Renamed Deck")

    def test_renaming_onto_a_binder_name_keeps_the_place_and_says_why(self):
        r = self.rename_deck("Trade binder")
        self.linked.refresh_from_db()
        self.assertEqual(self.linked.name, "Trade binder")
        self.assertEqual(self.linked.source_binder, "Made Up Deck")
        self.assertEqual(OwnedCopy.objects.get(printing__card=self.rock).location, "Trade binder")
        self.assertContains(self.client.get(r["Location"]), "already has a binder called")

    def test_renaming_the_place_renames_the_deck(self):
        self.client.post(reverse("collection:binder_rename"), {"binder": "Made Up Deck", "name": "New Name"})
        self.linked.refresh_from_db()
        self.assertEqual((self.linked.name, self.linked.source_binder), ("New Name", "New Name"))

    def test_collection_shows_decks_apart_from_binders(self):
        page = self.client.get(reverse("collection:list"))
        self.assertContains(page, '<h2 class="placehead">Binders</h2>')
        self.assertContains(page, '<h2 class="placehead">Decks</h2>')
        self.assertContains(page, 'class="binder isdeck"')
        one = self.client.get(reverse("collection:list"), {"location": "Made Up Deck"})
        self.assertContains(one, '<span class="kindchip">deck</span>')
        self.assertContains(one, "The cards in your deck")
        self.assertNotContains(one, "This binder is the deck")

    def test_places_name_the_deck(self):
        page = self.client.get(reverse("cards:detail", args=[self.bolt.pk]))
        self.assertContains(page, 'class="wheredeck"')
        listing = self.client.get(reverse("collection:list"), {"q": "Test"})
        self.assertContains(listing, 'class="wheredeck"')


class CollectionFilterTests(DeckTestBase):
    def names(self, **params):
        page = self.client.get(reverse("collection:list"), params)
        return sorted(c.printing.card.name for c in page.context["page"])

    def setUp(self):
        super().setUp()
        self.own(self.bolt, location="Box")
        self.own(self.rock, location="Shelf")
        OwnedCopy.objects.filter(printing__card=self.rock).update(quantity=3)

    def test_filters(self):
        everything = ["Test Bolt", "Test Rock"]
        self.assertEqual(self.names(), everything)
        self.assertEqual(self.names(role="ramp"), ["Test Rock"])
        self.assertEqual(self.names(dupes="on"), ["Test Rock"])
        self.assertEqual(self.names(type="instant"), ["Test Bolt"])
        self.assertEqual(self.names(mv_max="0"), [])
        self.assertEqual(self.names(added="7"), everything)
        self.assertEqual(self.names(colors="C"), ["Test Rock"])
        self.assertEqual(self.names(price_min="1000"), [])
        self.assertEqual(self.names(mv_min="nonsense", deck="999999"), everything)
        deck = self.deck("Has bolt", self.bolt)
        self.assertNotIn("Test Bolt", self.names(deck=deck.pk))
        self.assertEqual(self.names(spare="on"), ["Test Rock"])

    def test_filters_show_as_chips_and_the_view_sticks(self):
        page = self.client.get(reverse("collection:list"), {"role": "ramp", "location": "Shelf", "view": "grid"})
        self.assertEqual([c["label"] for c in page.context["chips"]], ["Ramp"])
        self.assertEqual(page.context["shown"]["copies"], 3)
        self.assertEqual(self.client.get(reverse("collection:list")).context["view"], "grid")


class TabRowTests(DeckTestBase):
    def test_collection_and_deck_pages_share_their_tabs(self):
        for url, tab in (("collection:list", "Cards"), ("collection:wishlists", "Wish lists"), ("collection:value", "Value history"),
                         ("collection:warnings", "Short cards"), ("collection:arena", "MTG Arena"),
                         ("decks:list", "My decks"), ("decks:explore", "Explore precons"), ("decks:compare", "Compare")):
            with self.subTest(url=url):
                self.assertContains(self.client.get(reverse(url)), f'aria-current="page">{tab}</a>')

    def test_decks_page_shows_grades_and_remembers_its_order(self):
        self.deck("Zed", self.bolt)
        deck = self.deck("Alpha", self.rock)
        page = self.client.get(reverse("decks:list"), {"sort": "changed", "view": "list"})
        self.assertContains(page, "Weakest:")
        self.assertContains(page, reverse("decks:upgrades", args=[deck.pk]))
        again = self.client.get(reverse("decks:list")).context
        self.assertEqual((again["sort"], again["view"]), ("changed", "list"))
        self.assertEqual([r["deck"].name for r in again["rows"]], ["Alpha", "Zed"])

    def test_building_blocks_page_shows_code_and_escapes_names(self):
        page = self.client.get(reverse("blocks"))
        self.assertContains(page, "{% cardpic card")
        self.assertContains(page, "&lt;ul class=&quot;tiles&quot;&gt;")
        self.client.post(reverse("collection:wishlist_new"), {"name": "<b>Wants</b>"})
        self.assertContains(self.client.get(reverse("collection:wishlists")), "&lt;b&gt;Wants&lt;/b&gt;")
