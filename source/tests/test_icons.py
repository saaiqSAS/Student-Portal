import json
import socket
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from django.conf import settings
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from portal.branding import brand_context, load_branding


class BrandingIconTests(SimpleTestCase):
    def test_school_mark_replaces_default_favicon(self):
        with TemporaryDirectory() as directory:
            data_dir = Path(directory)
            branding_dir = data_dir / "branding"
            branding_dir.mkdir()
            (branding_dir / "school.png").write_bytes(b"")
            (data_dir / "portal_settings.json").write_text(
                json.dumps({"logo_mark": "school.png"}),
                encoding="utf-8",
            )

            with override_settings(DATA_DIR=data_dir), patch(
                "portal.branding.static",
                side_effect=lambda path: "/static/" + path,
            ):
                branding = brand_context(None)["portal_brand"]

        self.assertEqual(branding["favicon_url"], "/brand/mark/")
        self.assertEqual(branding["favicon_ico_url"], "")
        self.assertEqual(branding["apple_touch_icon_url"], "/brand/mark/")

    def test_default_favicon_uses_app_icons_without_school_mark(self):
        with patch("portal.branding.static", side_effect=lambda path: "/static/" + path):
            branding = brand_context(None)["portal_brand"]

        self.assertEqual(branding["favicon_url"], "/static/portal/icon-32.png")
        self.assertEqual(branding["favicon_ico_url"], "/static/portal/favicon.ico")
        self.assertEqual(branding["apple_touch_icon_url"], "/static/portal/icon-512.png")

    def test_gui_sets_icon_on_active_window(self):
        from manager import apply_window_icon

        icon_path = Path("icon-32.ico")
        window = Mock()
        with patch(
            "manager.default_icon_path",
            side_effect=lambda name: icon_path if name.endswith(".ico") else None,
        ):
            apply_window_icon(window)

        window.iconbitmap.assert_any_call(str(icon_path))


class PortSettingsTests(SimpleTestCase):
    def test_branding_allows_any_valid_port(self):
        with TemporaryDirectory() as directory:
            data_dir = Path(directory)
            for port in (1, 80, 443, 1024, 65535):
                (data_dir / "portal_settings.json").write_text(
                    json.dumps({"port": port}), encoding="utf-8",
                )
                with override_settings(DATA_DIR=data_dir):
                    self.assertEqual(load_branding()["port"], port)
            for port in (0, -1, 65536, "invalid"):
                (data_dir / "portal_settings.json").write_text(
                    json.dumps({"port": port}), encoding="utf-8",
                )
                with override_settings(DATA_DIR=data_dir):
                    self.assertEqual(load_branding()["port"], 8765)

    def test_control_panel_allows_any_valid_port(self):
        from manager import _valid_port

        self.assertEqual(_valid_port(80), 80)
        self.assertEqual(_valid_port(1), 1)
        self.assertEqual(_valid_port(65535), 65535)
        self.assertEqual(_valid_port(0), 8765)
        self.assertEqual(_valid_port(65536), 8765)


class LanAccessTests(TestCase):
    @override_settings(STORAGES={
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    })
    def test_django_accepts_lan_ip_host_by_default(self):
        self.assertIn("*", settings.ALLOWED_HOSTS)
        response = self.client.get(reverse("login"), HTTP_HOST="192.168.1.50:8765")
        self.assertEqual(response.status_code, 200)

    def test_control_panel_detects_lan_address(self):
        import manager

        probe = Mock()
        probe.getsockname.return_value = ("169.254.10.20", 1234)
        address = socket.AF_INET
        addrinfo = [
            (address, socket.SOCK_STREAM, 6, "", ("169.254.83.107", 0)),
            (address, socket.SOCK_STREAM, 6, "", ("192.168.1.50", 0)),
        ]
        with patch("manager.socket.socket", return_value=probe), patch(
            "manager.socket.getaddrinfo", return_value=addrinfo,
        ):
            self.assertEqual(manager._detect_local_ip(), "192.168.1.50")

    def test_control_panel_falls_back_to_loopback_without_lan_address(self):
        import manager

        probe = Mock()
        probe.getsockname.return_value = ("127.0.0.1", 1234)
        with patch("manager.socket.socket", return_value=probe), patch(
            "manager.socket.getaddrinfo", return_value=[],
        ):
            self.assertEqual(manager._detect_local_ip(), "127.0.0.1")

    def test_control_panel_urls_use_pc_network_address(self):
        import manager

        info = {"exists": True, "installed_here": True, "state": "running", "error": ""}
        data = {
            "state": "running", "server_running": True, "pid": 4321, "port": 9123,
            "updated_at": "2026-01-01T00:00:00Z", "event_id": 0, "last_error": "",
        }
        health = {"ok": True, "pid": 4321, "port": 9123}
        with patch.object(manager, "local_ip", return_value="192.168.1.50"):
            status = manager.classify_status(info, data, health)
        self.assertEqual(status["key"], "running")
        self.assertEqual(status["url"], "http://192.168.1.50:9123/")
