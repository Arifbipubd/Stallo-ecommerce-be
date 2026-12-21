from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0027_jobapplication_unique_phone"),
    ]

    operations = [
        migrations.AlterField(
            model_name="jobpost",
            name="role",
            field=models.CharField(
                blank=True,
                choices=[
                    ("team_member", "Team Member"),
                    ("in_charge", "In-charge"),
                    ("rider", "Rider"),
                    ("cashier", "Cashier"),
                ],
                default="",
                help_text="Unused. Applicants pick positions on the website.",
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name="jobapplication",
            name="positions",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="jobapplication",
            name="note",
            field=models.TextField(blank=True, default="", max_length=2000),
        ),
    ]
