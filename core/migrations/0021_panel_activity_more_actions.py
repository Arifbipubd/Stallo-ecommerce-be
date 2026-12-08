from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0020_outlet_delivery_areas"),
    ]

    operations = [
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
                ],
                max_length=32,
            ),
        ),
    ]
