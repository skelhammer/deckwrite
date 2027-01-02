from django.core.management.base import BaseCommand

from cards.stores import sync_stores


class Command(BaseCommand):
    help = "Load Card Kingdom's and Mana Pool's prices now (a card data sync also does this)."

    def handle(self, *args, **options):
        for store, n in sync_stores(self.stdout.write).items():
            self.stdout.write(self.style.SUCCESS(f"{store}: {n:,} printings"))
