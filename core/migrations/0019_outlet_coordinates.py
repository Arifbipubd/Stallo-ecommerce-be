from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0018_panel_activity"),
    ]

    operations = [
        migrations.AddField(
            model_name="outlet",
            name="latitude",
            field=models.DecimalField(blank=True, decimal_places=6, max_digits=9, null=True),
        ),
        migrations.AddField(
            model_name="outlet",
            name="longitude",
            field=models.DecimalField(blank=True, decimal_places=6, max_digits=9, null=True),
        ),
    ]
