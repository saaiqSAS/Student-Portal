"""Add the school's starter grade and subject lists without overwriting edits."""
import json
from pathlib import Path
import sys

from django.core.management.base import BaseCommand

from portal.models import Grade, Subject
from portal.years import get_active_year


def curriculum_file():
    if getattr(sys, "frozen", False):
        root = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
        return root / "portal" / "data" / "default_curriculum.json"
    return Path(__file__).resolve().parents[2] / "data" / "default_curriculum.json"


class Command(BaseCommand):
    help = "Create any missing default grades and subjects. Existing records are kept as configured."

    def handle(self, *args, **options):
        data = json.loads(curriculum_file().read_text(encoding="utf-8"))
        grades_added = 0
        subjects_added = 0
        for index, row in enumerate(data["grades"], start=1):
            _, created = Grade.objects.get_or_create(
                name=row["name"],
                defaults={"key_stage": row.get("key_stage", ""), "sort_order": index * 10, "active": True},
            )
            grades_added += int(created)
        for name in data["subjects"]:
            _, created = Subject.objects.get_or_create(name=name, defaults={"active": True})
            subjects_added += int(created)
        year = get_active_year()
        self.stdout.write(self.style.SUCCESS(
            f"Starter curriculum ready ({grades_added} grades and {subjects_added} subjects added). "
            f"Current academic year: {year.name}."
        ))
