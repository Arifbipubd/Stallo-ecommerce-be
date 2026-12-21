from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0025_careers"),
    ]

    operations = [
        migrations.AddField(
            model_name="jobpost",
            name="description",
            field=models.TextField(
                blank=True,
                default="",
                help_text="Full job description shown on the website vacancy page.",
            ),
        ),
    ]
