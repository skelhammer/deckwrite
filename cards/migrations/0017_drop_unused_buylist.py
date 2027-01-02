from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ('cards', '0016_selling'),
    ]

    operations = [
        migrations.RemoveField(
            model_name='printing',
            name='price_buylist',
        ),
        migrations.RemoveField(
            model_name='printing',
            name='price_buylist_foil',
        ),
    ]
