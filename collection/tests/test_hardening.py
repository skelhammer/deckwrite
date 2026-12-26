"""Security limits and the bugs found in the December 2026 review."""

import uuid
from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from cards.models import SyncLog
from cards.sync import SOURCE, running_sync
from collection import ai, deck_views, history
from collection.models import AiQuestion, DeckSlot, OwnedCopy, WishItem, WishList

from .test_decks import DeckTestBase


class LoginLimitTests(DeckTestBase):
    def setUp(self):
        super().setUp()
        self.client.logout()
        cache.clear()
        self.addCleanup(cache.clear)

    @override_settings(LOGIN_MAX_FAILURES=3)
    def test_wrong_passwords_pause_logins_on_both_pages(self):
        good = {"username": "player", "password": "not-a-real-password-1"}
        for _ in range(3):
            self.client.post(reverse("login"), {**good, "password": "wrong"})
        for url in (reverse("login"), "/admin/login/"):
            self.assertContains(self.client.post(url, good), "Too many wrong passwords", status_code=429)
        cache.clear()
        self.assertEqual(self.client.post(reverse("login"), good).status_code, 302)


class StaffOnlyTests(DeckTestBase):
    def test_other_players_cannot_sync_or_ask(self):
        deck = self.deck("Mine", self.bolt)
        self.assertEqual(self.client.post(reverse("cards:sync")).status_code, 403)
        self.assertEqual(self.client.post(reverse("decks:ask_post", args=[deck.pk]), {"question": "Hi"}).status_code, 403)
        self.assertNotContains(self.client.get(reverse("decks:view", args=[deck.pk])), "Ask AI")


class InterruptedWorkTests(DeckTestBase):
    def test_sync_cut_off_by_closing_the_app(self):
        log = SyncLog.objects.create(source=SOURCE)
        self.assertEqual(running_sync(), log)  # just starting
        SyncLog.objects.filter(pk=log.pk).update(started_at=timezone.now() - timedelta(minutes=5))
        with mock.patch("cards.sync._sync_lock_held", return_value=True):
            self.assertEqual(running_sync(), log)
        self.assertIsNone(running_sync())

    def test_question_cut_off_by_closing_the_app(self):
        q = AiQuestion.objects.create(owner=self.user, question="Old")
        ai.fail_stopped()
        q.refresh_from_db()
        self.assertEqual(q.status, "pending")
        AiQuestion.objects.update(created_at=timezone.now() - timedelta(days=1))
        ai.fail_stopped()
        q.refresh_from_db()
        self.assertEqual(q.status, "failed")


class KeepDetailsTests(DeckTestBase):
    def test_restore_and_commander_keep_tags_and_finish(self):
        deck = self.deck("Kept", self.bolt, self.legend, tags=["combo"], finish="foil")
        version = history.snapshot(deck, "Then")
        deck.slots.all().delete()
        history.restore(deck, version)
        for slot in deck.slots.all():
            self.assertEqual((slot.tags, slot.finish), (["combo"], "foil"))
        deck_views._to_command_zone(deck, deck.slots.get(card=self.legend))
        slot = deck.slots.get(board=DeckSlot.Board.COMMANDER)
        self.assertEqual((slot.tags, slot.finish), (["combo"], "foil"))

    def test_shared_copy_leaves_out_maybeboard_and_tags(self):
        deck = self.deck("Shared", self.bolt, user=self.other, tags=["secret"])
        DeckSlot.all_objects.create(deck=deck, card=self.rock, board=DeckSlot.Board.MAYBE)
        deck.share_token = uuid.uuid4()
        deck.save()
        self.client.post(reverse("shared_copy", args=[deck.share_token]))
        copied = DeckSlot.all_objects.filter(deck__owner=self.user)
        self.assertEqual([(s.card, s.tags) for s in copied], [(self.bolt, [])])

    def test_card_page_add_updates_the_deck_of_that_box(self):
        deck = self.deck("Box", self.bolt)
        deck.source_binder = "Box"
        deck.save()
        self.client.post(reverse("collection:copy_add", args=[self.rock.pk]), {
            "printing": self.rock.default_printing_id, "quantity": 1, "condition": "NM", "finish": "nonfoil", "location": "Box"})
        self.assertTrue(deck.slots.filter(card=self.rock).exists())
        self.assertTrue(OwnedCopy.objects.filter(owner=self.user, location="Box").exists())


class BadInputTests(DeckTestBase):
    def test_bad_values_never_crash(self):
        deck = self.deck("Odd", self.bolt)
        slot = deck.slots.get()
        wl = WishList.objects.create(owner=self.user, name="Wants")
        item = WishItem.objects.create(wishlist=wl, card=self.bolt, quantity=1)
        self.assertEqual(self.client.get(reverse("collection:value") + "?deck=abc").status_code, 404)
        self.assertEqual(self.client.post(reverse("decks:slot_version", args=[deck.pk, slot.pk]), {"printing": "abc"}).status_code, 404)
        self.client.post(reverse("decks:slot_step", args=[deck.pk, slot.pk]), {"delta": "99999"})
        slot.refresh_from_db()
        self.assertEqual(slot.quantity, 9999)
        self.assertRedirects(self.client.post(reverse("collection:wishlist_rename", args=[wl.pk]), {"name": "x" * 150}), reverse("collection:wishlist", args=[wl.pk]))
        for text in ("nan", "inf", "9" * 30):
            self.client.post(reverse("collection:wishitem_alert", args=[item.pk]), {"below": text})
            item.refresh_from_db()
            self.assertIsNone(item.alert_below)

    def test_return_address_stays_on_this_site(self):
        for bad in ("https://evil.example/", "//evil.example/", "/\\evil.example"):
            for name in ("No such card", "Test Bolt"):
                r = self.client.post(reverse("collection:wishlist_add_any"), {"name": name, "next": bad})
                self.assertTrue(r.url.startswith("/collection/wishlists/"), r.url)
