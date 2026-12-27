"""Packaged/local Waitress entry point. Runtime state is kept beside the app."""
import os
import socket
import sys
from pathlib import Path
import json


if getattr(sys, "frozen", False):
    app_home = Path(sys.executable).resolve().parent
    bundled_root = Path(getattr(sys, "_MEIPASS", app_home))
else:
    app_home = Path(__file__).resolve().parent
    bundled_root = app_home

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
os.environ.setdefault("PORTAL_DATA_DIR", str(app_home / "data"))
data_dir = Path(os.environ["PORTAL_DATA_DIR"])
settings_file = data_dir / "portal_settings.json"
try:
    settings = json.loads(settings_file.read_text(encoding="utf-8"))
except (OSError, ValueError, TypeError):
    settings = {}
os.environ.setdefault("PORTAL_PORT", str(settings.get("port", 8765)))
if getattr(sys, "frozen", False):
    os.environ.setdefault("PORTAL_STATIC_DIR", str(bundled_root / "bundled_static"))

import django  # noqa: E402
from django.core.management import call_command  # noqa: E402
from waitress import serve  # noqa: E402

django.setup()
call_command("migrate", interactive=False, run_syncdb=True)
call_command("seed_curriculum")
from config.wsgi import application  # noqa: E402


def _lan_ip():
    """Return this PC's LAN IPv4 address for display (fallback 127.0.0.1)."""
    candidates = []
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect(("10.255.255.255", 1))
            candidates.append(probe.getsockname()[0])
        finally:
            probe.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            candidates.append(info[4][0])
    except OSError:
        pass
    for address in candidates:
        if (address and address != "0.0.0.0" and not address.startswith("127.")
                and not address.startswith("169.254.")):
            return address
    for address in candidates:
        if address and address != "0.0.0.0" and not address.startswith("127."):
            return address
    return "127.0.0.1"


host = os.environ.get("PORTAL_HOST", "0.0.0.0")
port = int(os.environ.get("PORTAL_PORT", "8765"))
display_host = _lan_ip() if host in ("", "0.0.0.0", "::") else host
print("Student Portal listening on http://%s:%s/ (bind %s)" % (display_host, port, host), flush=True)
serve(application, host=host, port=port, threads=12, connection_limit=1000)
