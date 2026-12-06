from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0015_standalone_addons"),
    ]

    operations = [
        migrations.AddField(
            model_name="order",
            name="payment_status",
            field=models.CharField(
                choices=[("unpaid", "Unpaid"), ("paid", "Paid"), ("failed", "Failed")],
                default="unpaid",
                help_text="Online: unpaid until SSLCommerz confirms. COD stays unpaid (cash later).",
                max_length=10,
            ),
        ),
        migrations.AddField(
            model_name="order",
            name="ssl_sessionkey",
            field=models.CharField(blank=True, default="", max_length=100),
        ),
        migrations.AddField(
            model_name="order",
            name="ssl_val_id",
            field=models.CharField(blank=True, default="", max_length=100),
        ),
        migrations.AlterField(
            model_name="order",
            name="payment_method",
            field=models.CharField(
                choices=[("cod", "Cash on delivery"), ("ssl", "Online payment (SSLCommerz)")],
                default="cod",
                max_length=10,
            ),
        ),
    ]
