import json
from pathlib import Path

from django.core.management.base import BaseCommand

from core.models import AddOn, Category, MenuItem, Outlet, TodaysOffer

# Names for the category ids used in menu.json. Existing categories keep any name/order edited in admin.
CATEGORY_NAMES = {
    "special": "Specials",
    "combo": "Combos",
    "single": "Wings & bites",
    "burger": "Burgers",
    "sides": "Sides",
}

# What the storefront showed as "Today's offers" before the admin could pick them.
STARTER_OFFERS = ["bucket-26", "bogo-burger", "pkg-3", "pkg-10"]

# What the storefront suggested as extras before the admin could pick them.
STARTER_ADDONS = ["fries", "wrap", "nuggets", "pops", "hot-wings", "garlic-wings"]

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "menu.json"
AREAS_FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "delivery_areas.json"


class Command(BaseCommand):
    help = "Load the Stallo menu and outlets from core/fixtures/menu.json (safe to re-run)."

    def handle(self, *args, **options):
        data = json.loads(FIXTURE.read_text(encoding="utf-8"))
        areas_by_slug = {}
        if AREAS_FIXTURE.exists():
            areas_by_slug = json.loads(AREAS_FIXTURE.read_text(encoding="utf-8"))

        categories = {}
        for order, (slug, name) in enumerate(CATEGORY_NAMES.items()):
            categories[slug], _ = Category.objects.get_or_create(slug=slug, defaults={"name": name, "sort_order": order})

        for order, item in enumerate(data["items"]):
            MenuItem.objects.update_or_create(
                slug=item["id"],
                defaults={
                    "name": item["name"],
                    "price": item["price"],
                    "category": categories[item["category"]],
                    "blurb": item.get("blurb", ""),
                    "featured": item.get("featured", False),
                    "sort_order": order,
                },
            )
        for order, outlet in enumerate(data["outlets"]):
            obj, _ = Outlet.objects.update_or_create(
                slug=outlet["id"],
                defaults={
                    "name": outlet["name"],
                    "address": outlet["address"],
                    "phone": outlet["phone"],
                    "sort_order": order,
                },
            )
            # Merge fixture areas; keep any lines the admin already added.
            area_lines = [ln.strip() for ln in (areas_by_slug.get(outlet["id"]) or []) if ln.strip()]
            if area_lines:
                existing = [ln.strip() for ln in (obj.delivery_areas or "").splitlines() if ln.strip()]
                seen = {ln.casefold() for ln in existing}
                merged = list(existing)
                for ln in area_lines:
                    if ln.casefold() not in seen:
                        merged.append(ln)
                        seen.add(ln.casefold())
                text = "\n".join(merged)
                if text != (obj.delivery_areas or "").strip():
                    obj.delivery_areas = text
                    obj.save(update_fields=["delivery_areas"])
        if not TodaysOffer.objects.exists():  # never refill after the admin has made their own picks
            for order, slug in enumerate(STARTER_OFFERS):
                item = MenuItem.objects.filter(slug=slug).first()
                if item:
                    TodaysOffer.objects.create(menu_item=item, sort_order=order)
        if not AddOn.objects.exists():  # likewise: never refill after the admin has made their own picks
            for order, slug in enumerate(STARTER_ADDONS):
                item = MenuItem.objects.filter(slug=slug).first()
                if item:
                    AddOn.objects.create(
                        slug=item.slug,
                        name=item.name,
                        price=item.price,
                        blurb=item.blurb or "",
                        image=item.image.name if item.image else "",
                        sort_order=order,
                        is_active=True,
                    )
        self.stdout.write(self.style.SUCCESS(f"Seeded {len(data['items'])} menu items and {len(data['outlets'])} outlets."))
