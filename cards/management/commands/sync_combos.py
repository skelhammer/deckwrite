from django.core.management.base import BaseCommand

from cards.combos import sync_combos


class Command(BaseCommand):
    help = "Download Commander Spellbook's combos and load them (a card data sync also does this, weekly)."

    def handle(self, *args, **options):
        self.stdout.write(self.style.SUCCESS(f"{sync_combos(self.stdout.write, force=True):,} combos"))
