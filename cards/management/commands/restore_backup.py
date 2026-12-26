from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connections

from cards import backups


class Command(BaseCommand):
    help = "Put the whole app back to one of its backups. Close the app first."

    def handle(self, *args, **options):
        found = backups.backups()
        if not found:
            raise CommandError(f"No backups in {settings.BACKUP_DIR}")
        for i, b in enumerate(found, 1):
            self.stdout.write(f"{i:3}. {b.made_at:%b %d, %Y %H:%M}  {b.label}  ({b.size / 1e6:.0f} MB)")
        choice = input("Number of the backup to go back to (Enter to cancel): ").strip()
        if not choice:
            self.stdout.write("Nothing was changed.")
            return
        if not choice.isdigit() or not 1 <= int(choice) <= len(found):
            raise CommandError("That isn't one of the numbers. Nothing was changed.")
        picked = found[int(choice) - 1]
        self.stdout.write("Everything since then (cards, decks, logins) will be replaced. What you have now is backed up first.")
        if input("Type RESTORE to go ahead: ").strip().upper() != "RESTORE":
            self.stdout.write("Nothing was changed.")
            return
        live = settings.DATABASES["default"]["NAME"]
        connections.close_all()
        if backups.in_use(live):
            raise CommandError("The app is still open. Close its window, then try again. Nothing was changed.")
        self.stdout.write("Backing up what you have now and putting the backup in place...")
        try:
            backups.restore(picked)
        except Exception as exc:
            raise CommandError(f"Restore failed: {exc}") from exc
        self.stdout.write(self.style.SUCCESS(f"Done: the app is back to {picked.made_at:%b %d, %Y %H:%M}. Start it with run.cmd."))
