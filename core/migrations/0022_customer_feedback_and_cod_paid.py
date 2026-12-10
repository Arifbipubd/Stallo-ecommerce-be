from django.db import migrations, models
import core.images


def mark_completed_cod_paid(apps, schema_editor):
    Order = apps.get_model("core", "Order")
    Order.objects.filter(
        status="completed",
        payment_method="cod",
    ).exclude(payment_status="paid").update(payment_status="paid")


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0021_panel_activity_more_actions"),
    ]

    operations = [
        migrations.CreateModel(
            name="CustomerFeedback",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=120)),
                ("phone", models.CharField(blank=True, default="", max_length=20)),
                ("email", models.EmailField(blank=True, default="", max_length=254)),
                ("message", models.TextField(max_length=2000)),
                ("rating", models.PositiveSmallIntegerField(blank=True, help_text="Optional 1–5 stars.", null=True)),
                (
                    "image",
                    models.ImageField(
                        blank=True,
                        help_text="Optional photo up to 8 MB; resized before storage.",
                        upload_to=core.images.feedback_image_path,
                        validators=[core.images.validate_image_size],
                    ),
                ),
                ("is_read", models.BooleanField(default=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
            options={
                "verbose_name": "customer feedback",
                "verbose_name_plural": "customer feedback",
                "ordering": ["-created_at"],
            },
        ),
        migrations.AlterField(
            model_name="order",
            name="payment_status",
            field=models.CharField(
                choices=[("unpaid", "Unpaid"), ("paid", "Paid"), ("failed", "Failed")],
                default="unpaid",
                help_text="Online: unpaid until SSLCommerz confirms. COD becomes paid when the order is completed.",
                max_length=10,
            ),
        ),
        migrations.RunPython(mark_completed_cod_paid, noop_reverse),
    ]
