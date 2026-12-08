from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0019_outlet_coordinates"),
    ]

    operations = [
        migrations.AddField(
            model_name="outlet",
            name="delivery_areas",
            field=models.TextField(
                blank=True,
                default="",
                help_text="Neighbourhoods this outlet delivers to, one per line. Required together with the map pin radius.",
            ),
        ),
    ]
