from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0016_order_sslcommerz"),
    ]

    operations = [
        migrations.AlterField(
            model_name="order",
            name="status",
            field=models.CharField(
                choices=[
                    ("pending", "Pending (needs confirmation call)"),
                    ("confirmed", "Confirmed"),
                    ("preparing", "Preparing"),
                    ("out_for_delivery", "Out for delivery"),
                    ("completed", "Completed"),
                    ("cancelled", "Cancelled"),
                    ("unfinished", "Unfinished"),
                ],
                default="pending",
                max_length=20,
            ),
        ),
    ]
