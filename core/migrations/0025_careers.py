from django.db import migrations, models
import django.db.models.deletion

import core.images


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0024_todaysoffer_time_window"),
    ]

    operations = [
        migrations.CreateModel(
            name="JobPost",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                (
                    "role",
                    models.CharField(
                        choices=[
                            ("team_member", "Team Member"),
                            ("in_charge", "In-charge"),
                            ("rider", "Rider"),
                            ("cashier", "Cashier"),
                        ],
                        max_length=20,
                    ),
                ),
                ("title", models.CharField(max_length=120)),
                ("blurb", models.TextField(blank=True, default="", max_length=800)),
                (
                    "is_active",
                    models.BooleanField(
                        default=True,
                        help_text="Untick to hide from the website without deleting.",
                    ),
                ),
                (
                    "sort_order",
                    models.PositiveIntegerField(default=0, help_text="Smaller numbers show first."),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
            options={
                "verbose_name": "job post",
                "verbose_name_plural": "job posts",
                "ordering": ["sort_order", "-created_at"],
            },
        ),
        migrations.CreateModel(
            name="JobApplication",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=120)),
                ("phone", models.CharField(max_length=20)),
                (
                    "cv",
                    models.FileField(
                        upload_to=core.images.cv_file_path,
                        validators=[core.images.validate_cv_file],
                    ),
                ),
                ("is_read", models.BooleanField(default=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "job",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="applications",
                        to="core.jobpost",
                    ),
                ),
            ],
            options={
                "verbose_name": "job application",
                "verbose_name_plural": "job applications",
                "ordering": ["-created_at"],
            },
        ),
        migrations.AlterField(
            model_name="panelactivity",
            name="action",
            field=models.CharField(
                choices=[
                    ("login", "Logged in"),
                    ("logout", "Logged out"),
                    ("password_change", "Changed own password"),
                    ("password_reset", "Reset another user's password"),
                    ("user_create", "Created user"),
                    ("user_update", "Updated user"),
                    ("user_delete", "Deleted user"),
                    ("order_status", "Changed order status"),
                    ("menu_create", "Added menu item"),
                    ("menu_update", "Updated menu item"),
                    ("menu_delete", "Deleted menu item"),
                    ("category_create", "Added category"),
                    ("category_update", "Updated category"),
                    ("category_delete", "Deleted category"),
                    ("offer_create", "Added offer"),
                    ("offer_update", "Updated offer"),
                    ("offer_delete", "Deleted offer"),
                    ("addon_create", "Added add-on"),
                    ("addon_update", "Updated add-on"),
                    ("addon_delete", "Deleted add-on"),
                    ("outlet_create", "Added outlet"),
                    ("outlet_update", "Updated outlet"),
                    ("outlet_delete", "Deleted outlet"),
                    ("job_create", "Added job"),
                    ("job_update", "Updated job"),
                    ("job_delete", "Deleted job"),
                ],
                max_length=32,
            ),
        ),
    ]
