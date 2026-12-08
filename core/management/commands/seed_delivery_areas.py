"""Fill empty outlet.delivery_areas from fixtures/delivery_areas.json (safe to re-run)."""

from __future__ import annotations

import json
from pathlib import Path

from django.core.management.base import BaseCommand

from core.models import Outlet

AREAS_FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "delivery_areas.json"


class Command(BaseCommand):
    help = "Seed delivery area lists onto outlets that still have an empty list."

    def add_arguments(self, parser):
        parser.add_argument(
            "--force",
            action="store_true",
            help="Overwrite existing delivery_areas from the fixture.",
        )

    def handle(self, *args, **options):
        data = json.loads(AREAS_FIXTURE.read_text(encoding="utf-8"))
        updated = 0
        for slug, lines in data.items():
            outlet = Outlet.objects.filter(slug=slug).first()
            if outlet is None:
                self.stdout.write(self.style.WARNING(f"Skip missing outlet: {slug}"))
                continue
            text = "\n".join(lines)
            if not options["force"] and (outlet.delivery_areas or "").strip():
                continue
            outlet.delivery_areas = text
            outlet.save(update_fields=["delivery_areas"])
            updated += 1
            self.stdout.write(f"  {slug}: {len(lines)} areas")
        self.stdout.write(self.style.SUCCESS(f"Updated delivery areas on {updated} outlet(s)."))
