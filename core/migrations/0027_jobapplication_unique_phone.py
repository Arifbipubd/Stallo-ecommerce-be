import re

from django.db import migrations, models

_PHONE_RE = re.compile(r"^(?:\+?88)?(01[3-9]\d{8})$")


def _normalize(value: str) -> str:
    match = _PHONE_RE.match(re.sub(r"[\s-]", "", value or ""))
    return match.group(1) if match else (value or "")


def normalize_and_dedupe(apps, schema_editor):
    JobApplication = apps.get_model("core", "JobApplication")
    seen = {}
    for row in JobApplication.objects.order_by("created_at", "id"):
        phone = _normalize(row.phone)
        key = (row.job_id, phone)
        if key in seen:
            row.delete()
            continue
        if row.phone != phone:
            row.phone = phone
            row.save(update_fields=["phone"])
        seen[key] = row.pk


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0026_jobpost_description"),
    ]

    operations = [
        migrations.RunPython(normalize_and_dedupe, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="jobapplication",
            constraint=models.UniqueConstraint(fields=("job", "phone"), name="uniq_job_application_phone"),
        ),
    ]
