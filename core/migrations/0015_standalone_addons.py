import django.db.models.deletion
from django.db import migrations, models

import core.images


def copy_menu_into_addons(apps, schema_editor):
    AddOn = apps.get_model("core", "AddOn")
    for addon in AddOn.objects.select_related("menu_item").all():
        item = addon.menu_item
        addon.slug = item.slug
        addon.name = item.name
        addon.price = item.price
        addon.blurb = item.blurb or ""
        if item.image:
            addon.image = item.image.name
        addon.save(update_fields=["slug", "name", "price", "blurb", "image"])


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0014_menuitem_weekdays"),
    ]

    operations = [
        migrations.AddField(
            model_name="addon",
            name="slug",
            field=models.SlugField(blank=True, editable=False, help_text="Made from the name automatically.", max_length=50, null=True),
        ),
        migrations.AddField(
            model_name="addon",
            name="name",
            field=models.CharField(blank=True, default="", max_length=120),
        ),
        migrations.AddField(
            model_name="addon",
            name="price",
            field=models.PositiveIntegerField(default=0, help_text="Price in BDT (whole taka)."),
        ),
        migrations.AddField(
            model_name="addon",
            name="blurb",
            field=models.CharField(blank=True, default="", max_length=300),
        ),
        migrations.AddField(
            model_name="addon",
            name="image",
            field=models.ImageField(
                blank=True,
                help_text="Optional photo up to 8 MB; resized before storage.",
                upload_to=core.images.addon_image_path,
                validators=[core.images.validate_image_size],
            ),
        ),
        migrations.RunPython(copy_menu_into_addons, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="addon",
            name="slug",
            field=models.SlugField(blank=True, editable=False, help_text="Made from the name automatically.", unique=True),
        ),
        migrations.AlterField(
            model_name="addon",
            name="name",
            field=models.CharField(max_length=120),
        ),
        migrations.AlterField(
            model_name="addon",
            name="price",
            field=models.PositiveIntegerField(help_text="Price in BDT (whole taka)."),
        ),
        migrations.RemoveField(
            model_name="addon",
            name="menu_item",
        ),
        migrations.AddField(
            model_name="orderitem",
            name="addon",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="core.addon",
            ),
        ),
        migrations.AlterField(
            model_name="orderitem",
            name="menu_item",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="core.menuitem",
            ),
        ),
    ]
