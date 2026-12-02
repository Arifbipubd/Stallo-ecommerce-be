from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0010_menuitem_image_required"),
    ]

    operations = [
        migrations.AddField(
            model_name="order",
            name="email",
            field=models.EmailField(
                blank=True,
                default="",
                help_text="Customer email for the order confirmation.",
                max_length=254,
            ),
        ),
    ]
