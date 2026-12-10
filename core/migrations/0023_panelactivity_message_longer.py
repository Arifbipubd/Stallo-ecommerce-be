from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0022_customer_feedback_and_cod_paid"),
    ]

    operations = [
        migrations.AlterField(
            model_name="panelactivity",
            name="message",
            field=models.CharField(max_length=400),
        ),
    ]
