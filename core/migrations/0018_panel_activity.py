from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0017_order_unfinished_status"),
    ]

    operations = [
        migrations.CreateModel(
            name="PanelActivity",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                (
                    "action",
                    models.CharField(
                        choices=[
                            ("login", "Logged in"),
                            ("logout", "Logged out"),
                            ("password_change", "Changed own password"),
                            ("password_reset", "Reset another user's password"),
                            ("user_create", "Created user"),
                            ("user_update", "Updated user"),
                            ("user_delete", "Deleted user"),
                        ],
                        max_length=32,
                    ),
                ),
                ("actor_username", models.CharField(blank=True, default="", max_length=150)),
                ("target_username", models.CharField(blank=True, default="", max_length=150)),
                ("message", models.CharField(max_length=240)),
                ("ip_address", models.CharField(blank=True, default="", max_length=64)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
            options={
                "verbose_name_plural": "panel activities",
                "ordering": ["-created_at"],
            },
        ),
    ]
