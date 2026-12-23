from django.apps import AppConfig
from pathlib import Path
import sys


class PortalConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "portal"
    path = str(Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1])) / "portal")

    def ready(self):
        from . import signals  # noqa: F401
