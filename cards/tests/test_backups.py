import datetime as dt
import tempfile
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from cards import backups, sync
from cards.models import SyncLog
from collection.models import OwnedCopy
from collection.tests.test_decks import DeckTestBase


class BackupFileTests(SimpleTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        settings = override_settings(BACKUP_DIR=self.folder, BACKUP_KEEP=2)
        settings.enable()
        self.addCleanup(settings.disable)
        self.addCleanup(setattr, backups, "last_error", "")

    def old(self, days, kind="sync"):
        made = dt.datetime.now() - dt.timedelta(days=days)
        path = self.folder / f"mtg-{made:%Y%m%d-%H%M%S}-{kind}.dump"
        path.write_bytes(b"x")
        return path

    def test_keeps_the_newest_of_each_sort_and_leaves_other_files(self):
        oldest, middle, manual, other = self.old(3), self.old(2), self.old(9, "manual"), self.folder / "notes.dump"
        other.write_text("mine")
        with mock.patch.object(backups, "_run", side_effect=lambda tool, *a: Path(a[2]).write_bytes(b"dump")):
            made = backups.make("sync")
        self.assertFalse(oldest.exists())
        self.assertTrue(all(p.exists() for p in (middle, manual, other, made.path)))

    def test_failure_is_remembered_and_leaves_no_file(self):
        with mock.patch.object(backups, "_run", side_effect=backups.BackupError("no room")):
            with self.assertRaises(backups.BackupError):
                backups.make()
        self.assertEqual((backups.last_error, list(self.folder.iterdir())), ("no room", []))


class BackupPageTests(DeckTestBase):
    def test_only_staff_can_back_up(self):
        with mock.patch.object(backups, "make") as make:
            self.assertEqual(self.client.post(reverse("cards:backup")).status_code, 403)
        make.assert_not_called()
        self.assertNotContains(self.client.get(reverse("cards:settings")), "Back up now")

    def test_nothing_is_deleted_when_the_backup_fails(self):
        self.own(self.bolt)
        with mock.patch.object(backups, "make", side_effect=backups.BackupError("no room")):
            page = self.client.post(reverse("collection:reset"), {"confirm": "DELETE"})
        self.assertContains(page, "Delete without a backup")
        self.assertTrue(OwnedCopy.objects.filter(owner=self.user).exists())
        self.client.post(reverse("collection:reset"), {"confirm": "DELETE", "no_backup": "1"})
        self.assertFalse(OwnedCopy.objects.filter(owner=self.user).exists())

    def test_restore_needs_staff_and_the_typed_word(self):
        picked = backups.Backup(Path("mtg-20260101-120000-manual.dump"), dt.datetime(2026, 1, 1, 12), "manual")
        with mock.patch.object(backups, "backups", return_value=[]), mock.patch.object(backups, "restore") as restore:
            self.assertEqual(self.client.post(reverse("cards:backup_restore")).status_code, 403)
            self.user.is_staff = True
            self.user.save()
            self.client.post(reverse("cards:backup_restore"), {"backup": "../x.dump", "confirm": "RESTORE"})
        with mock.patch.object(backups, "restore") as restore2, mock.patch("cards.views.backups.backups", return_value=[picked]):
            self.client.post(reverse("cards:backup_restore"), {"backup": picked.path.name, "confirm": "no"})
            restore.assert_not_called()
            restore2.assert_not_called()
            self.client.post(reverse("cards:backup_restore"), {"backup": picked.path.name, "confirm": "restore"})
            restore2.assert_called_once_with(picked)


class SyncOnStartTests(DeckTestBase):
    def test_syncs_until_one_succeeds_that_day(self):
        with mock.patch.object(sync, "start_sync_in_background") as start:
            self.assertFalse(sync.sync_on_start())  # setUp's sync succeeded today
            SyncLog.objects.update(finished_at=timezone.now() - dt.timedelta(days=1))
            SyncLog.objects.create(source=sync.SOURCE, status=SyncLog.Status.FAILED, finished_at=timezone.now())
            SyncLog.objects.create(source=sync.SOURCE)  # cut off by closing the app
            self.assertTrue(sync.sync_on_start())
            start.assert_called_once_with(auto=True)
            start.side_effect = RuntimeError("no database")
            self.assertFalse(sync.sync_on_start())
