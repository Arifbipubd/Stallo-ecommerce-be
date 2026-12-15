from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0023_panelactivity_message_longer"),
    ]

    operations = [
        migrations.AddField(
            model_name="todaysoffer",
            name="start_time",
            field=models.TimeField(
                blank=True,
                help_text="Local time the offer becomes live (blank = from the start of the day).",
                null=True,
            ),
        ),
        migrations.AddField(
            model_name="todaysoffer",
            name="end_time",
            field=models.TimeField(
                blank=True,
                help_text="Local time the offer stops (blank = until the end of the day).",
                null=True,
            ),
        ),
    ]
