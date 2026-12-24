import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from django.test import SimpleTestCase, override_settings

from portal.branding import brand_context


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
