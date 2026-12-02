from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0012_orderactivity"),
    ]

    operations = [
        migrations.AddField(
            model_name="todaysoffer",
            name="weekdays",
            field=models.JSONField(
                blank=True,
                default=list,
                help_text="Weekdays this offer runs (0=Mon … 6=Sun). Empty = every day.",
            ),
        ),
    ]
