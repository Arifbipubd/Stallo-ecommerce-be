"""Merge fixture delivery areas onto outlets (adds missing lines; safe to re-run)."""

from __future__ import annotations

import json
from pathlib import Path

from django.core.management.base import BaseCommand

from core.models import Outlet

AREAS_FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "delivery_areas.json"


class Command(BaseCommand):
    help = "Merge delivery area lists from the fixture onto outlets (keeps admin-added lines)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--force",
            action="store_true",
            help="Replace delivery_areas entirely with the fixture list.",
        )

    def handle(self, *args, **options):
        data = json.loads(AREAS_FIXTURE.read_text(encoding="utf-8"))
        updated = 0
        for slug, lines in data.items():
            outlet = Outlet.objects.filter(slug=slug).first()
            if outlet is None:
                self.stdout.write(self.style.WARNING(f"Skip missing outlet: {slug}"))
                continue

            fixture_lines = [ln.strip() for ln in lines if ln.strip()]
            if options["force"]:
                merged = fixture_lines
            else:
                existing = [ln.strip() for ln in (outlet.delivery_areas or "").splitlines() if ln.strip()]
                seen = {ln.casefold() for ln in existing}
                merged = list(existing)
                for ln in fixture_lines:
                    if ln.casefold() not in seen:
                        merged.append(ln)
                        seen.add(ln.casefold())

            text = "\n".join(merged)
            if text == (outlet.delivery_areas or "").strip():
                continue
            outlet.delivery_areas = text
            outlet.save(update_fields=["delivery_areas"])
            updated += 1
            self.stdout.write(f"  {slug}: {len(merged)} areas")
        self.stdout.write(self.style.SUCCESS(f"Updated delivery areas on {updated} outlet(s)."))
