from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0013_todaysoffer_weekdays"),
    ]

    operations = [
        migrations.AddField(
            model_name="menuitem",
            name="weekdays",
            field=models.JSONField(
                blank=True,
                default=list,
                help_text="Weekdays this item is on the menu (0=Mon … 6=Sun). Empty = every day.",
            ),
        ),
        migrations.AlterField(
            model_name="menuitem",
            name="is_available",
            field=models.BooleanField(default=True, help_text="Untick to take it off the menu completely."),
        ),
    ]
