"""Desktop tray control panel for the background Student Portal service."""
import json
import os
from pathlib import Path
import queue
import shutil
import socket
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from datetime import datetime, timezone
import tkinter as tk
from tkinter import colorchooser, filedialog, messagebox, simpledialog, ttk

import service_control

try:  # Packaging installs these; keep source runs usable if they are missing.
    import pystray
    from PIL import Image, ImageDraw, ImageFont, ImageOps
except Exception:  # pragma: no cover - exercised only without tray dependencies
    pystray = None
    Image = ImageDraw = ImageFont = ImageOps = None


DEFAULTS = {"school_name": "Your School", "primary_color": "#9900CC", "port": 8765,
            "logo_mark": "", "logo_full": ""}
IMAGE_TYPES = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
DEFAULT_COLOR = "#9900CC"
POLL_MS = 900
HEALTH_INTERVAL = 2.0
STARTUP_GRACE_SECONDS = 12.0
PENDING_TIMEOUT_SECONDS = 35.0
PENDING_TIMEOUT_AFTER_SETUP = 45.0

TRAY_BUSY_STATES = {"starting", "restarting", "stopping"}
TRAY_ACTIVE_STATES = service_control.ACTIVE_SERVICE_STATES


def app_directory():
    if not getattr(sys, "frozen", False):
        return Path(__file__).resolve().parent
    executable_home = Path(sys.executable).resolve().parent
    # The GUI runtime is kept under runtime/, while data and tools sit beside
    # the small root launcher. Resolve the portable root from that layout.
    return executable_home.parent if executable_home.name.casefold() == "runtime" else executable_home


def _resource_roots():
    roots = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        roots.append(Path(meipass))
    try:
        roots.append(Path(__file__).resolve().parent)
    except (NameError, OSError):
        pass
    try:
        home = app_directory()
    except Exception:
        home = None
    if home is not None:
        roots.extend((home, home / "runtime"))
    unique = []
    for root in roots:
        try:
            resolved = Path(root)
        except TypeError:
            continue
        if resolved not in unique:
            unique.append(resolved)
    return unique


def default_icon_path(filename):
    """Find a bundled or source icon file by its name."""
    name = Path(str(filename or "")).name
    if not name:
        return None
    for root in _resource_roots():
        candidate = root / "imgs" / name
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    return None


def apply_window_icon(window):
    """Set the bundled portal icon on this Tk window and future dialogs."""
    ico = default_icon_path("icon-32.ico") or default_icon_path("icon-512.ico")
    if ico is not None:
        for set_icon in (
            lambda: window.iconbitmap(str(ico)),
            lambda: window.iconbitmap(default=str(ico)),
        ):
            try:
                set_icon()
            except Exception:
                pass
    png = default_icon_path("icon-512.png")
    if png is not None:
        try:
            photo = tk.PhotoImage(master=window, file=str(png))
            window.iconphoto(True, photo)
            setattr(window, "_portal_window_icon", photo)
        except Exception:
            pass


def _valid_port(value, fallback=8765):
    try:
        port = int(value)
    except (TypeError, ValueError):
        return fallback
    return port if 1 <= port <= 65535 else fallback


_LOCAL_IP = {"value": "", "checked_at": 0.0}


def _detect_local_ip():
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


def local_ip(max_age=10.0):
    """Return this PC's LAN IPv4 address, falling back to loopback."""
    now = time.time()
    cached = _LOCAL_IP["value"]
    if cached and now - _LOCAL_IP["checked_at"] < max_age:
        return cached
    value = _detect_local_ip()
    _LOCAL_IP["value"] = value
    _LOCAL_IP["checked_at"] = now
    return value


def portal_url(port, host=None):
    """Build the browser URL for the portal using this PC's network address."""
    return "http://%s:%s/" % (host or local_ip(), _valid_port(port))


def _parse_utc(text):
    if not text:
        return None
    try:
        value = str(text).strip()
        if value.endswith("Z"):
            value = value[:-1] + "+00:00"
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    except (TypeError, ValueError, OverflowError):
        return None


def _state_age(updated_at, now):
    timestamp = _parse_utc(updated_at)
    if timestamp is None:
        return float("inf")
    return max(0.0, now - timestamp)


def classify_status(service_info, state_data, health, fallback_port=8765, now=None):
    """Combine SCM, supervisor state-file, and HTTP health into one UI state."""
    now = time.time() if now is None else now
    info = service_info or {}
    data = state_data or {}
    health = health or {}
    service_exists = bool(info.get("exists"))
    installed_here = bool(info.get("installed_here"))
    scm_state = str(info.get("state") or "")
    service_error = str(info.get("error") or "")
    file_state = str(data.get("state") or "").lower()
    last_error = str(data.get("last_error") or "")
    server_running = bool(data.get("server_running"))
    try:
        server_pid = int(data.get("pid") or 0)
    except (TypeError, ValueError):
        server_pid = 0
    fallback_port = _valid_port(fallback_port)
    port = fallback_port
    if installed_here and scm_state in service_control.ACTIVE_SERVICE_STATES:
        port = _valid_port(data.get("port"), fallback_port)
    url = portal_url(port)

    if service_error and not service_exists:
        key, label = "error", "Service unavailable"
        detail = "Could not check the background service: %s" % service_error
    elif not service_exists:
        key, label = "not_installed", "Not installed"
        detail = ("Install the background service to start the portal automatically when Windows "
                  "boots, even before anyone signs in.")
    elif not installed_here:
        key, label = "needs_repair", "Needs repair"
        detail = ("The service points to another folder: %s. Choose Repair background service to "
                  "use this copy." % (info.get("bin_path") or "unknown location"))
    elif scm_state == "start_pending":
        key, label = "starting", "Starting…"
        detail = "Waiting for the portal server to respond."
    elif scm_state == "stop_pending":
        key, label = "stopping", "Stopping…"
        detail = "Stopping the portal server."
    elif scm_state == "stopped":
        if file_state == "failed":
            key, label = "failed", "Server failed"
            detail = "The portal server stopped after an automatic retry."
            if last_error:
                detail += " " + last_error
            detail += " Check the server log, then start it again."
        else:
            key, label = "stopped", "Stopped"
            detail = "The background service is installed but stopped. Use Start portal to run it."
    elif scm_state == "running":
        if file_state == "failed":
            key, label = "failed", "Server failed"
            detail = "The portal server stopped after an automatic retry."
            if last_error:
                detail += " " + last_error
            detail += " Check the server log, then start it again."
        elif file_state == "restarting":
            key, label = "restarting", "Restarting…"
            detail = "The portal server stopped unexpectedly and is restarting automatically."
        elif file_state == "running" or server_running:
            try:
                health_pid = int(health.get("pid") or 0)
                health_port = _valid_port(health.get("port"), 0)
            except (TypeError, ValueError):
                health_pid, health_port = 0, 0
            healthy = bool(health.get("ok")) and health_pid == server_pid and health_port == port
            if healthy:
                key, label = "running", "Running"
                detail = "The background service is running and the portal is responding."
            else:
                age = _state_age(data.get("updated_at"), now)
                if age < STARTUP_GRACE_SECONDS:
                    key, label = "starting", "Starting…"
                    detail = "Waiting for the portal server to respond. First start can take a moment."
                else:
                    key, label = "unresponsive", "Not responding"
                    detail = ("The background service is running but the portal is not responding. "
                              "Restart Portal Server from the tray, or stop and start it again.")
        else:
            key, label = "starting", "Starting…"
            detail = "Waiting for the portal server to respond."
    else:
        key, label = "error", "Service unavailable"
        detail = "The background service is in an unexpected state (%s)." % (scm_state or "unknown")

    service_active = installed_here and scm_state in service_control.ACTIVE_SERVICE_STATES
    can_start = installed_here and scm_state == "stopped" and key in ("stopped", "failed")
    can_stop = installed_here and service_active
    can_restart = installed_here and scm_state in ("running", "stopped", "start_pending", "paused")
    try:
        event_id = int(data.get("event_id") or 0)
    except (TypeError, ValueError):
        event_id = 0
    return {
        "key": key,
        "label": label,
        "detail": detail,
        "port": port,
        "url": url,
        "service_exists": service_exists,
        "installed_here": installed_here,
        "scm_state": scm_state,
        "service_error": service_error,
        "can_start": can_start,
        "can_stop": can_stop,
        "can_restart": can_restart,
        "open_enabled": key == "running",
        "server_pid": server_pid,
        "event_id": event_id,
        "last_event": str(data.get("last_event") or ""),
        "last_event_message": str(data.get("last_event_message") or ""),
        "last_error": last_error,
    }


def probe_port(port, timeout=1.2):
    """Return (ok, error) for the portal's local loopback health endpoint."""
    try:
        request = urllib.request.Request(
            "http://127.0.0.1:%s/login/" % int(port),
            headers={"User-Agent": "StudentPortalTrayHealth/1.0"},
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            response.read(64)
            return response.status < 500, "" if response.status < 500 else "HTTP %s" % response.status
    except urllib.error.HTTPError as exc:
        return exc.code < 500, "HTTP %s" % exc.code
    except Exception as exc:
        return False, str(exc)


def _valid_hex_color(color, fallback=DEFAULT_COLOR):
    text = str(color or "").strip()
    if len(text) == 7 and text[0] == "#" and all(ch in "0123456789abcdefABCDEF" for ch in text[1:]):
        return text.upper()
    return fallback


def _tray_font(size):
    for name in ("segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except Exception:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def build_tray_image(group, color=DEFAULT_COLOR, logo_path=None, app_icon_path=None):
    """Draw the tray badge: app/school logo with running, busy, or down state."""
    if Image is None:
        return None
    size = 64
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    if group == "running":
        base = _valid_hex_color(color)
    elif group == "busy":
        base = "#D97706"
    else:
        base = "#4B5563"
    resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", 1)
    drew_logo = False

    if logo_path:
        draw.ellipse((3, 3, 60, 60), fill=base)
        try:
            logo = Image.open(str(logo_path)).convert("RGBA")
            if group == "down":
                logo = ImageOps.grayscale(logo).convert("RGBA")
            logo.thumbnail((32, 32), resample)
            draw.ellipse((12, 12, 51, 51), fill="#FFFFFF")
            image.alpha_composite(logo, (32 - logo.width // 2, 32 - logo.height // 2))
            drew_logo = True
        except Exception:
            drew_logo = False
    else:
        if app_icon_path is None:
            app_icon_path = default_icon_path("icon-512.png")
        if app_icon_path:
            try:
                app_icon = Image.open(str(app_icon_path)).convert("RGBA")
                if group == "down":
                    app_icon = ImageOps.grayscale(app_icon).convert("RGBA")
                margin = 6 if group == "busy" else 4
                app_icon.thumbnail((size - margin * 2, size - margin * 2), resample)
                draw.rounded_rectangle((1, 1, size - 2, size - 2), radius=15, fill=base)
                image.alpha_composite(
                    app_icon,
                    ((size - app_icon.width) // 2, (size - app_icon.height) // 2),
                )
                drew_logo = True
            except Exception:
                drew_logo = False

    if not drew_logo:
        if not logo_path:
            draw.ellipse((3, 3, 60, 60), fill=base)
        font = _tray_font(24)
        text_color = "#FFFFFF" if group != "down" else "#E5E7EB"
        draw.text((32, 31), "SP", font=font, fill=text_color, anchor="mm")
    if group == "down":
        draw.ellipse((39, 39, 61, 61), fill="#FFFFFF")
        draw.ellipse((42, 42, 58, 58), fill="#DC2626")
    return image


class PortalManager:
    def __init__(self, root, show_event=None, start_hidden=False):
        self.root = root
        self.home = app_directory()
        self.data_dir = self.home / "data"
        self.config_path = self.data_dir / "portal_settings.json"
        self.show_event = show_event
        self.start_hidden = start_hidden
        self.settings = dict(DEFAULTS)
        self.logo_sources = {"logo_mark": "", "logo_full": ""}
        self._closing = False
        self._busy = False
        self._busy_label = ""
        self._pending_action = None
        self._pending_deadline = 0.0
        self._in_result_dialog = False
        self._after_ids = set()
        self._ui_queue = queue.Queue()
        self._status = {}
        self._last_status_key = ""
        self._last_event_id = 0
        self._unresponsive_notified = False
        self._first_hide_hint_shown = False
        self._tray_icon = None
        self._tray_snapshot = {}
        self._tray_title = ""
        self._tray_visual_sig = None
        self._tray_lock = threading.RLock()
        self._health_lock = threading.Lock()
        self._health = {"ok": False, "pid": 0, "port": 0, "checked_at": 0.0, "error": ""}
        self._health_target = (0, _valid_port(DEFAULTS["port"]))
        self._health_stop = threading.Event()

        self.root.title("Student Portal · Control Panel")
        apply_window_icon(self.root)
        self.root.geometry("740x736")
        self.root.minsize(680, 640)
        self.root.configure(bg="#f4f5f7")
        self._style()
        self._load()
        self._apply_accent(self.color_var.get())
        self._build()
        self._last_event_id = service_control.read_event_ack(self.data_dir)
        self._init_tray()
        self._health_thread = threading.Thread(target=self._health_loop, name="portal-health", daemon=True)
        self._health_thread.start()
        self.root.protocol("WM_DELETE_WINDOW", self._hide_window)
        self._refresh_state_once()
        self._after(POLL_MS, self._poll_status)
        self._after(60, self._drain_ui_queue)
        self._after(150, self._poll_show_event)
        if not start_hidden:
            self.show_window()

    def _after(self, delay_ms, callback):
        holder = {}
        def run():
            self._after_ids.discard(holder.get("after_id"))
            if not self._closing:
                callback()
        holder["after_id"] = self.root.after(delay_ms, run)
        self._after_ids.add(holder["after_id"])
        return holder["after_id"]

    def _style(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("TFrame", background="#f4f5f7")
        style.configure("Card.TFrame", background="#ffffff")
        style.configure("TLabel", background="#f4f5f7", foreground="#22252a", font=("Segoe UI", 10))
        style.configure("Card.TLabel", background="#ffffff", foreground="#22252a", font=("Segoe UI", 10))
        style.configure("Muted.TLabel", background="#f4f5f7", foreground="#686d76", font=("Segoe UI", 9))
        style.configure("CardMuted.TLabel", background="#ffffff", foreground="#5b616b", font=("Segoe UI", 9))
        style.configure("Title.TLabel", background="#f4f5f7", foreground="#9900CC", font=("Segoe UI", 18, "bold"))
        style.configure("Sub.TLabel", background="#f4f5f7", foreground="#686d76", font=("Segoe UI", 10))
        style.configure("Section.TLabel", background="#ffffff", foreground="#30343a", font=("Segoe UI", 12, "bold"))
        style.configure("Footer.TLabel", background="#f4f5f7", foreground="#9900CC", font=("Segoe UI", 9, "bold"))
        style.configure("DialogTitle.TLabel", background="#f4f5f7", foreground="#22252a", font=("Segoe UI", 13, "bold"))
        style.configure("DialogBody.TLabel", background="#f4f5f7", foreground="#30343a", font=("Segoe UI", 10))
        style.configure("DialogSub.TLabel", background="#f4f5f7", foreground="#22252a", font=("Segoe UI", 10, "bold"))
        style.configure("TButton", font=("Segoe UI", 9), padding=(9, 4))
        style.configure("Primary.TButton", font=("Segoe UI", 9, "bold"), padding=(10, 4), background="#9900CC", foreground="#ffffff")
        style.map("Primary.TButton", background=[("active", "#7800a0"), ("pressed", "#650086")], foreground=[("active", "#ffffff")])
        style.configure("SmallDanger.TButton", font=("Segoe UI", 9), padding=(7, 4), foreground="#9b3232")
        style.map("SmallDanger.TButton", foreground=[("active", "#7f2020")])
        style.configure("TEntry", padding=4)

    def _load(self):
        self.data_dir.mkdir(parents=True, exist_ok=True)
        try:
            saved = json.loads(self.config_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            saved = {}
        self.settings = dict(DEFAULTS)
        if isinstance(saved, dict):
            self.settings.update({key: saved.get(key, default) for key, default in DEFAULTS.items()})
        self.settings["port"] = _valid_port(self.settings.get("port"))
        if hasattr(self, "school_var"):
            self.school_var.set(str(self.settings["school_name"]))
            self.color_var.set(str(self.settings["primary_color"]))
            self.port_var.set(str(self.settings["port"]))
            for key in self.logo_sources:
                self.logo_vars[key].set(str(self.settings.get(key, "")))
            return
        self.school_var = tk.StringVar(value=str(self.settings["school_name"]))
        self.color_var = tk.StringVar(value=str(self.settings["primary_color"]))
        self.port_var = tk.StringVar(value=str(self.settings["port"]))
        self.logo_vars = {key: tk.StringVar(value=self.settings.get(key, "")) for key in self.logo_sources}

    def _build(self):
        outer = ttk.Frame(self.root, padding=(18, 10, 18, 8))
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, text="Student Portal", style="Title.TLabel").pack(anchor="w")
        ttk.Label(outer, text="Configure your school portal, run it in the background, and manage local data.",
                  style="Sub.TLabel").pack(anchor="w", pady=(1, 6))

        status = ttk.Frame(outer, style="Card.TFrame", padding=(12, 6))
        status.pack(fill="x", pady=(0, 6))
        ttk.Label(status, text="SERVER", style="Card.TLabel", font=("Segoe UI", 9, "bold")).pack(side="left")
        self.status_var = tk.StringVar(value="Starting…")
        self.url_var = tk.StringVar(value="")
        ttk.Label(status, textvariable=self.status_var, style="Card.TLabel").pack(side="left", padx=(10, 0))
        ttk.Label(status, textvariable=self.url_var, style="Card.TLabel", foreground="#777").pack(side="right")

        card = ttk.Frame(outer, style="Card.TFrame", padding=10)
        card.pack(fill="x", pady=(0, 6))
        ttk.Label(card, text="School setup and appearance", style="Section.TLabel").grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 4))
        ttk.Label(card, text="School name", style="Card.TLabel").grid(row=1, column=0, sticky="w", pady=1)
        ttk.Entry(card, textvariable=self.school_var).grid(row=1, column=1, columnspan=3, sticky="ew", padx=(12, 0), pady=1)
        ttk.Label(card, text="Portal color", style="Card.TLabel").grid(row=2, column=0, sticky="w", pady=1)
        ttk.Entry(card, textvariable=self.color_var, width=14).grid(row=2, column=1, sticky="ew", padx=(12, 7), pady=1)
        ttk.Button(card, text="Choose color", command=self._choose_color).grid(row=2, column=2, sticky="w", pady=1)
        self.color_preview = tk.Label(card, text="  ", bg=self.color_var.get(), relief="solid", bd=1, width=4)
        self.color_preview.grid(row=2, column=3, sticky="e", padx=(6, 0), pady=1)
        ttk.Label(card, text="Server port", style="Card.TLabel").grid(row=3, column=0, sticky="w", pady=1)
        ttk.Entry(card, textvariable=self.port_var, width=14).grid(row=3, column=1, sticky="w", padx=(12, 0), pady=1)
        ttk.Label(card, text="This PC + local network", style="Card.TLabel", foreground="#777").grid(row=3, column=2, sticky="w", padx=9)
        self._logo_row(card, 4, "School logo", "logo_mark")
        self._logo_row(card, 5, "Logo with name", "logo_full")
        self.save_button = ttk.Button(card, text="Save school settings", style="Primary.TButton", command=self._save)
        self.save_button.grid(row=6, column=1, columnspan=3, sticky="e", pady=(5, 0))
        card.columnconfigure(1, weight=1)
        card.columnconfigure(3, weight=1)

        actions = ttk.Frame(outer, style="Card.TFrame", padding=10)
        actions.pack(fill="x", pady=(0, 6))
        ttk.Label(actions, text="Portal", style="Section.TLabel").grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 4))
        self.start_button = ttk.Button(actions, text="Start portal", style="Primary.TButton", command=self._start_clicked)
        self.start_button.grid(row=1, column=0, sticky="ew", padx=(0, 7))
        self.stop_button = ttk.Button(actions, text="Stop portal", command=self._stop_clicked)
        self.stop_button.grid(row=1, column=1, sticky="ew", padx=3)
        self.open_button = ttk.Button(actions, text="Open portal", command=self._open_portal)
        self.open_button.grid(row=1, column=2, sticky="ew", padx=(7, 0))
        self.setup_button = ttk.Button(actions, text="First-time administrator setup", command=self._open_setup)
        self.setup_button.grid(row=2, column=0, columnspan=2, sticky="ew", padx=(0, 7), pady=(5, 0))
        ttk.Button(actions, text="Open server log", command=self._open_log).grid(row=2, column=2, sticky="ew", padx=(7, 0), pady=(5, 0))
        for column in range(3):
            actions.columnconfigure(column, weight=1)

        service = ttk.Frame(outer, style="Card.TFrame", padding=10)
        service.pack(fill="x", pady=(0, 6))
        ttk.Label(service, text="Background service", style="Section.TLabel").grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 3))
        self.service_status_var = tk.StringVar(value="Checking…")
        self.service_detail_var = tk.StringVar(value="")
        ttk.Label(service, textvariable=self.service_status_var, style="Card.TLabel",
                  font=("Segoe UI", 10, "bold")).grid(row=0, column=2, columnspan=2, sticky="e", pady=(0, 3))
        ttk.Label(service, textvariable=self.service_detail_var, style="CardMuted.TLabel",
                  wraplength=640, justify="left").grid(row=1, column=0, columnspan=4, sticky="w", pady=(0, 5))
        self.service_button = ttk.Button(service, text="Install background service…", style="Primary.TButton",
                                         command=self._service_button_clicked)
        self.service_button.grid(row=2, column=0, columnspan=2, sticky="w")
        self.remove_service_button = ttk.Button(service, text="Remove background service…",
                                                style="SmallDanger.TButton", command=self._remove_service_clicked)
        self.remove_service_button.grid(row=2, column=2, columnspan=2, sticky="e")
        service.columnconfigure(0, weight=1)
        service.columnconfigure(1, weight=1)

        maintenance = ttk.Frame(outer, style="Card.TFrame", padding=10)
        maintenance.pack(fill="x")
        ttk.Label(maintenance, text="Maintenance", style="Section.TLabel").grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 4))
        self.quit_button = ttk.Button(maintenance, text="Quit Student Portal", command=self._request_quit)
        self.quit_button.grid(row=0, column=2, sticky="e", pady=(0, 4))
        ttk.Button(maintenance, text="Create backup", command=self._backup).grid(row=1, column=0, sticky="ew", padx=(0, 7))
        ttk.Button(maintenance, text="Factory reset…", style="SmallDanger.TButton", command=self._reset).grid(row=1, column=1, sticky="w", padx=3)
        ttk.Button(maintenance, text="Open tools folder", command=self._open_tools).grid(row=1, column=2, sticky="ew", padx=(7, 0))
        for column in range(3):
            maintenance.columnconfigure(column, weight=1)
        ttk.Label(outer, text="Portal files and records stay on this PC. Other devices on your local network can open "
                              "the portal while it is running.",
                  style="Sub.TLabel", wraplength=660).pack(anchor="w", pady=(5, 0))
        ttk.Label(outer, text="Powered by saaiqSAS Student Portal", style="Footer.TLabel").pack(anchor="center", pady=(1, 0))

    def _logo_row(self, parent, row, title, key):
        ttk.Label(parent, text=title, style="Card.TLabel").grid(row=row, column=0, sticky="w", pady=2)
        ttk.Entry(parent, textvariable=self.logo_vars[key], state="readonly").grid(row=row, column=1, columnspan=2, sticky="ew", padx=(12, 7), pady=2)
        buttons = ttk.Frame(parent, style="Card.TFrame")
        buttons.grid(row=row, column=3, sticky="e", pady=2)
        ttk.Button(buttons, text="Choose…", command=lambda: self._choose_logo(key)).pack(side="left")
        ttk.Button(buttons, text="Clear", command=lambda: self.logo_vars[key].set("")).pack(side="left", padx=(4, 0))

    def _init_tray(self):
        if pystray is None or Image is None:
            return
        try:
            image = build_tray_image("down", self.settings.get("primary_color"), self._tray_logo_path())
            menu = pystray.Menu(
                pystray.MenuItem(lambda item: self._snap("status_menu_text", "Status"), None, enabled=False),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Open Student Portal", lambda icon=None, item=None: self._post_ui(self._open_portal_for_tray),
                                 enabled=lambda item: self._snap("open_enabled", False)),
                pystray.MenuItem("Open Control Panel", lambda icon=None, item=None: self._post_ui(self.show_window), default=True),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Start Portal Server", lambda icon=None, item=None: self._post_ui(self._tray_start),
                                 enabled=lambda item: self._snap("can_start", False)),
                pystray.MenuItem("Stop Portal Server", lambda icon=None, item=None: self._post_ui(self._tray_stop),
                                 enabled=lambda item: self._snap("can_stop", False)),
                pystray.MenuItem("Restart Portal Server", lambda icon=None, item=None: self._post_ui(self._tray_restart),
                                 enabled=lambda item: self._snap("can_restart", False)),
                pystray.MenuItem(lambda item: self._snap("service_menu_label", "Install Background Service…"),
                                 lambda icon=None, item=None: self._post_ui(self._tray_service),
                                 visible=lambda item: self._snap("show_service_item", False)),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Quit", lambda icon=None, item=None: self._post_ui(self._request_quit)),
            )
            icon = pystray.Icon("saaiqSASStudentPortalTray", image, "Student Portal", menu)
            self._install_tray_locks(icon)
            self._tray_visual_sig = ("down", _valid_hex_color(self.settings.get("primary_color")), "", 0)
            self._tray_title = "Student Portal — Starting…"
            self._tray_icon = icon
            icon.run_detached()
        except Exception:
            self._tray_icon = None

    def _install_tray_locks(self, icon):
        lock = self._tray_lock
        for name in ("_update_icon", "_update_title", "_update_menu", "_notify", "_show", "_hide"):
            original = getattr(icon, name, None)
            if original is None:
                continue
            def wrapped(*args, _original=original, **kwargs):
                with lock:
                    return _original(*args, **kwargs)
            setattr(icon, name, wrapped)
        original_update_menu = icon.update_menu
        def safe_update_menu():
            with lock:
                return original_update_menu()
        icon.update_menu = safe_update_menu

    def _snap(self, key, default=None):
        snapshot = self._tray_snapshot
        return snapshot.get(key, default) if isinstance(snapshot, dict) else default

    def _post_ui(self, callback):
        self._ui_queue.put(callback)

    def _choose_color(self):
        chosen = colorchooser.askcolor(self.color_var.get(), parent=self.root, title="Choose portal accent color")
        if chosen and chosen[1]:
            self.color_var.set(chosen[1].upper())

    def _apply_accent(self, color):
        color = _valid_hex_color(color)
        rgb = tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))
        dark = "#%02X%02X%02X" % tuple(max(0, int(channel * .78)) for channel in rgb)
        style = ttk.Style(self.root)
        style.configure("Title.TLabel", foreground=color)
        style.configure("Footer.TLabel", foreground=color)
        style.configure("Primary.TButton", background=color, foreground="#ffffff")
        style.map("Primary.TButton", background=[("active", dark), ("pressed", dark)], foreground=[("active", "#ffffff")])
        if hasattr(self, "color_preview"):
            self.color_preview.configure(bg=color)

    def _choose_logo(self, key):
        path = filedialog.askopenfilename(parent=self.root, title="Choose a logo image",
                                          filetypes=[("Logo images", "*.png *.jpg *.jpeg *.webp *.gif"), ("All files", "*.*")])
        if path:
            self.logo_vars[key].set(path)

    def _save(self, quiet=False):
        if self._busy:
            return False
        status_before = self._live_status()
        was_running = bool(status_before["installed_here"] and status_before["scm_state"] == "running")
        previous_port = _valid_port(self.settings.get("port", 8765))
        name = self.school_var.get().strip()
        color = self.color_var.get().strip()
        try:
            port = int(self.port_var.get().strip())
        except ValueError:
            messagebox.showerror("Check the port", "Enter a number from 1 to 65535.", parent=self.root)
            return False
        if not name or len(name) > 100:
            messagebox.showerror("Check the school name", "Enter a school name of 1 to 100 characters.", parent=self.root)
            return False
        if len(color) != 7 or color[0] != "#" or any(c not in "0123456789abcdefABCDEF" for c in color[1:]):
            messagebox.showerror("Check the color", "Use a hex color such as #9900CC.", parent=self.root)
            return False
        if not 1 <= port <= 65535:
            messagebox.showerror("Check the port", "Enter a port from 1 to 65535.", parent=self.root)
            return False
        branding_dir = self.data_dir / "branding"
        branding_dir.mkdir(parents=True, exist_ok=True)
        logo_names = {}
        for key, variable in self.logo_vars.items():
            selected = variable.get().strip()
            if not selected:
                logo_names[key] = ""
                continue
            if selected == self.settings.get(key, ""):
                logo_names[key] = selected
                continue
            source = Path(selected)
            if not source.is_file() or source.suffix.lower() not in IMAGE_TYPES:
                messagebox.showerror("Logo file", "Choose a PNG, JPEG, WebP, or GIF image.", parent=self.root)
                return False
            filename = key + source.suffix.lower()
            try:
                shutil.copy2(source, branding_dir / filename)
            except OSError as exc:
                messagebox.showerror("Logo file", str(exc), parent=self.root)
                return False
            logo_names[key] = filename
        values = {"school_name": name, "primary_color": color.upper(), "port": port, **logo_names}
        temp = self.config_path.with_suffix(".tmp")
        temp.write_text(json.dumps(values, indent=2), encoding="utf-8")
        temp.replace(self.config_path)
        self.settings = values
        self._apply_accent(color.upper())
        self._refresh_state_once()
        if was_running and previous_port != port:
            if not quiet:
                messagebox.showinfo("Port changed", "Settings saved. Restarting the portal on port %s." % port, parent=self.root)
            self._run_background("Restarting portal on port %s…" % port, self._restart_for_port_change,
                                 self._finish_port_restart)
            return True
        if not quiet:
            messagebox.showinfo("Saved", "School name and branding saved.", parent=self.root)
        return True

    def _restart_for_port_change(self):
        ok, message = service_control.restart_service(timeout=20.0)
        if not ok:
            return False, message
        started, last_state = service_control.wait_for_service_state("running", timeout=12.0)
        if started:
            return True, message
        return False, "The background service did not restart (state: %s)." % (last_state or "unknown")

    def _finish_port_restart(self, result):
        self._set_busy(None)
        self._refresh_state_once()
        ok, message = self._result_tuple(result)
        if not ok:
            self.show_window()
            messagebox.showerror("Portal did not restart",
                                 "Settings were saved, but the portal did not restart on the new port.\n\n" + message,
                                 parent=self.root)

    @staticmethod
    def _result_tuple(result):
        if isinstance(result, tuple) and len(result) == 2:
            return bool(result[0]), str(result[1])
        if isinstance(result, Exception):
            return False, str(result)
        return False, str(result)

    def _url(self):
        return portal_url(self.settings.get("port", 8765))

    def _tray_logo_path(self):
        filename = str(self.settings.get("logo_mark") or "")
        if not filename or Path(filename).name != filename or Path(filename).suffix.lower() not in IMAGE_TYPES:
            return None
        path = self.data_dir / "branding" / filename
        return path if path.is_file() else None

    def _set_busy(self, label):
        self._busy = bool(label)
        self._busy_label = label or ""
        if not self._closing:
            self._render_ui()
            self._sync_tray()

    def _run_background(self, label, worker_fn, done_fn):
        if self._busy:
            return False
        self._set_busy(label)
        def run():
            try:
                result = worker_fn()
            except Exception as exc:
                result = exc
            self._ui_queue.put(lambda: done_fn(result))
        threading.Thread(target=run, name="portal-command", daemon=True).start()
        return True

    def _drain_ui_queue(self):
        if self._closing:
            return
        while True:
            try:
                callback = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            if self._closing:
                break
            try:
                callback()
            except Exception as exc:
                self._report_callback_error(exc)
        if not self._closing:
            self._after(60, self._drain_ui_queue)

    def _report_callback_error(self, exc):
        try:
            self.show_window()
            messagebox.showerror("Student Portal", "An unexpected error occurred:\n\n%s" % exc, parent=self.root)
        except Exception:
            pass

    def _poll_show_event(self):
        if self._closing:
            return
        try:
            if service_control.show_event_requested(self.show_event):
                self.show_window()
        except Exception:
            pass
        if not self._closing:
            self._after(150, self._poll_show_event)

    def show_window(self):
        if self._closing:
            return
        try:
            self.root.deiconify()
            self.root.state("normal")
            self.root.lift()
            self.root.attributes("-topmost", True)
            self._after(180, self._clear_topmost)
            self.root.focus_force()
        except tk.TclError:
            pass

    def _clear_topmost(self):
        if self._closing:
            return
        try:
            self.root.attributes("-topmost", False)
        except tk.TclError:
            pass

    def _hide_window(self):
        if self._closing:
            return
        self.root.withdraw()
        if not self._first_hide_hint_shown:
            self._first_hide_hint_shown = True
            self._notify_tray("Student Portal is still running in the background.\n"
                              "Use the tray icon to open this Control Panel, start or stop the server, or quit.",
                              "Student Portal")

    def _notify_tray(self, message, title="Student Portal"):
        icon = self._tray_icon
        if icon is None:
            return
        try:
            icon.notify(str(message)[:240], str(title)[:60])
        except Exception:
            pass

    def _set_health_target(self, pid, port):
        with self._health_lock:
            self._health_target = (int(pid or 0), _valid_port(port))

    def _health_loop(self):
        last_pid = 0
        last_port = 0
        last_probe = 0.0
        while not self._health_stop.wait(0.25):
            with self._health_lock:
                pid, port = self._health_target
            now = time.time()
            if not pid:
                with self._health_lock:
                    self._health = {"ok": False, "pid": 0, "port": port, "checked_at": now, "error": ""}
                last_pid, last_port = 0, port
                continue
            if pid != last_pid or port != last_port or now - last_probe >= HEALTH_INTERVAL:
                ok, error = probe_port(port)
                checked = time.time()
                with self._health_lock:
                    self._health = {"ok": ok, "pid": pid, "port": port, "checked_at": checked, "error": error}
                last_pid, last_port, last_probe = pid, port, checked

    def _configured_port(self):
        return _valid_port(self.settings.get("port", 8765))

    def _collect_status(self):
        service_info = service_control.query_service(self.home)
        state_data = service_control.read_service_state(self.data_dir)
        fallback_port = self._configured_port()
        target_pid, target_port = 0, fallback_port
        if (service_info.get("installed_here") and service_info.get("state") == "running"
                and state_data.get("state") == "running" and state_data.get("server_running")):
            try:
                candidate = int(state_data.get("pid") or 0)
            except (TypeError, ValueError):
                candidate = 0
            if candidate:
                target_pid = candidate
                target_port = _valid_port(state_data.get("port"), fallback_port)
        self._set_health_target(target_pid, target_port)
        with self._health_lock:
            health = dict(self._health)
        return classify_status(service_info, state_data, health, fallback_port)

    def _live_status(self):
        try:
            return self._collect_status()
        except Exception as exc:
            return classify_status({"exists": False, "error": str(exc)}, {}, {}, self._configured_port())

    def _set_pending(self, action, timeout=None):
        self._pending_action = action
        self._pending_deadline = time.time() + (PENDING_TIMEOUT_SECONDS if timeout is None else timeout)

    def _open_target(self, target, port):
        base = portal_url(port)
        webbrowser.open(base + ("setup/" if target == "setup" else ""))

    def _refresh_state_once(self):
        if self._closing:
            return
        status = self._live_status()
        self._status = status
        if not self._busy:
            self._handle_service_events(status)
            self._handle_pending_action(status)
        self._render_ui()
        self._sync_tray()
        self._last_status_key = status["key"]

    def _poll_status(self):
        if self._closing:
            return
        try:
            self._refresh_state_once()
        finally:
            if not self._closing:
                self._after(POLL_MS, self._poll_status)

    def _handle_service_events(self, status):
        key = status["key"]
        if key == "unresponsive":
            if not self._unresponsive_notified:
                self._unresponsive_notified = True
                self._notify_tray("The portal service is running but the portal is not responding. "
                                  "Use Restart Portal Server from the tray.", "Student Portal not responding")
        else:
            self._unresponsive_notified = False
        if not status["installed_here"]:
            return
        event_id = status["event_id"]
        if event_id <= self._last_event_id:
            return
        event = status["last_event"]
        if event == "failed":
            message = status["last_event_message"] or "The portal server stopped after an automatic retry."
            if status["last_error"]:
                message += "\n" + status["last_error"]
            self._notify_tray(message[:240], "Student Portal server failed")
        elif event == "restarting":
            message = status["last_event_message"] or "The portal server stopped unexpectedly and restarted automatically."
            self._notify_tray(message[:240], "Student Portal")
        self._last_event_id = event_id
        service_control.write_event_ack(self.data_dir, event_id)

    def _handle_pending_action(self, status):
        if self._in_result_dialog:
            return
        action = self._pending_action
        if not action:
            return
        key = status["key"]
        if key == "running":
            self._pending_action = None
            self._pending_deadline = 0.0
            self._open_target(action, status["port"])
            return
        if key == "failed":
            self._pending_action = None
            self._pending_deadline = 0.0
            self._show_start_failure(action, status)
            return
        if time.time() > self._pending_deadline:
            self._pending_action = None
            self._pending_deadline = 0.0
            self._show_start_failure(action, status)

    def _recent_log(self):
        log_path = self.data_dir / "server.log"
        try:
            lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-24:]
            text = "\n".join(lines).strip()
            return text[-2500:] if text else "The server log is empty."
        except OSError:
            return "The server log was not created."

    def _show_start_failure(self, action, status):
        self.show_window()
        if action == "setup":
            title = "First-time setup did not open"
            message = "The portal server did not start, so first-time administrator setup could not open."
        else:
            title = "Portal server did not start"
            message = "The portal server did not become ready."
        detail = status.get("detail") or ""
        body = message + ("\n\n" + detail if detail else "")
        body += "\n\nRecent server log:\n" + self._recent_log()
        messagebox.showerror(title, body, parent=self.root)

    def _render_ui(self):
        status = self._status or {}
        key = status.get("key", "starting")
        busy = self._busy
        if busy:
            self.status_var.set(self._busy_label)
        else:
            self.status_var.set(status.get("label", "Starting…"))
        self.url_var.set(status.get("url", "") if status.get("installed_here") else "")

        badge_map = {
            "not_installed": "Not installed",
            "needs_repair": "Needs repair",
            "stopped": "Installed · Stopped",
            "starting": "Installed · Starting…",
            "running": "Installed · Running",
            "restarting": "Installed · Restarting…",
            "stopping": "Installed · Stopping…",
            "failed": "Installed · Server failed",
            "unresponsive": "Installed · Not responding",
            "error": "Unavailable",
        }
        self.service_status_var.set(badge_map.get(key, "Checking…"))
        self.service_detail_var.set(status.get("detail", ""))

        service_exists = bool(status.get("service_exists"))
        self.service_button.configure(
            text="Repair background service…" if service_exists else "Install background service…",
            state="disabled" if busy else "normal",
        )
        self.remove_service_button.configure(state="normal" if (service_exists and not busy) else "disabled")
        self.save_button.configure(state="disabled" if busy else "normal")
        self.start_button.configure(state="disabled" if (busy or key in TRAY_BUSY_STATES) else "normal")
        self.stop_button.configure(state="normal" if (not busy and status.get("can_stop")) else "disabled")
        self.open_button.configure(state="disabled" if busy else "normal")
        self.setup_button.configure(state="disabled" if busy else "normal")
        self.quit_button.configure(state="disabled" if busy else "normal")

    def _sync_tray(self):
        status = self._status or {}
        key = status.get("key", "starting")
        label = status.get("label", "Starting…")
        url = status.get("url", "")
        installed_here = bool(status.get("installed_here"))
        busy = self._busy
        busy_label = self._busy_label
        if busy:
            status_menu = "Status: %s" % busy_label
            title = "Student Portal — %s" % busy_label
        else:
            status_menu = "Status: %s" % label
            if key == "failed" and status.get("last_error"):
                status_menu = "Status: %s — %s" % (label, status["last_error"])
            elif installed_here and key in ("running", "starting", "restarting", "stopping", "unresponsive", "failed"):
                status_menu += " · %s" % url
            title = "Student Portal — %s" % label
            if installed_here and key in ("running", "starting", "restarting", "stopping", "unresponsive", "failed"):
                title += " · %s" % url
        title = title[:127]
        snapshot = {
            "status_menu_text": status_menu[:110],
            "open_enabled": bool(status.get("open_enabled")) and not busy,
            "can_start": bool(status.get("can_start")) and not busy,
            "can_stop": bool(status.get("can_stop")) and not busy,
            "can_restart": bool(status.get("can_restart")) and not busy,
            "service_menu_label": "Repair Background Service…" if status.get("service_exists") else "Install Background Service…",
            "show_service_item": (not installed_here) and not busy,
        }
        previous = self._tray_snapshot
        self._tray_snapshot = snapshot
        icon = self._tray_icon
        if icon is None:
            return
        if key == "running":
            group = "running"
        elif key in TRAY_BUSY_STATES:
            group = "busy"
        else:
            group = "down"
        color = _valid_hex_color(self.settings.get("primary_color"))
        logo_path = self._tray_logo_path()
        try:
            logo_mtime = logo_path.stat().st_mtime_ns if logo_path else 0
        except OSError:
            logo_mtime = 0
        visual_sig = (group, color, str(logo_path or ""), logo_mtime)
        try:
            if visual_sig != self._tray_visual_sig:
                image = build_tray_image(group, color, logo_path)
                if image is not None:
                    icon.icon = image
                self._tray_visual_sig = visual_sig
            if title != self._tray_title:
                icon.title = title
                self._tray_title = title
            if snapshot != previous:
                icon.update_menu()
        except Exception:
            pass

    def _start_clicked(self):
        self._start("portal")

    def _start(self, then="portal"):
        if self._busy:
            return
        status = self._live_status()
        self._status = status
        key = status["key"]
        if key == "running":
            self._open_target(then, status["port"])
            return
        if key == "unresponsive":
            self._restart_portal(then=then)
            return
        if key in ("starting", "restarting"):
            self._set_pending(then)
            return
        if key == "stopping":
            return
        # Not running: save edits quietly first so the service picks up the
        # current port and school settings when it starts.
        if not self._save(quiet=True):
            return
        status = self._live_status()
        self._status = status
        key = status["key"]
        if key in ("not_installed", "needs_repair", "error"):
            self._prompt_install_service(then=then)
            return
        if key == "running":
            self._open_target(then, status["port"])
            return
        if key == "unresponsive":
            self._restart_portal(then=then)
            return
        if key in ("starting", "restarting"):
            self._set_pending(then)
            return
        if key not in ("stopped", "failed"):
            return
        self._set_pending(then)
        self._run_background("Starting portal…", self._start_service_blocking,
                             lambda result: self._finish_start_stop(result, "start"))

    def _start_service_blocking(self):
        ok, message = service_control.start_service()
        if not ok:
            return False, message
        started, last_state = service_control.wait_for_service_state("running", timeout=12.0)
        if started:
            return True, message
        return False, "The background service did not start (state: %s)." % (last_state or "unknown")

    def _finish_start_stop(self, result, action):
        self._set_busy(None)
        ok, message = self._result_tuple(result)
        if action == "start" and not ok:
            self._pending_action = None
            self._pending_deadline = 0.0
            self._refresh_state_once()
            self.show_window()
            messagebox.showerror("Could not start portal", message, parent=self.root)
            return
        self._refresh_state_once()
        if not ok:
            self.show_window()
            messagebox.showerror("Portal error", message, parent=self.root)

    def _stop_clicked(self):
        self._stop_portal()

    def _stop_portal(self):
        if self._busy:
            return
        status = self._live_status()
        self._status = status
        if status["key"] in ("not_installed", "needs_repair", "error"):
            self.show_window()
            messagebox.showinfo("Background service",
                                "The background service is not installed for this folder. "
                                "Use the Background service card to install or repair it first.",
                                parent=self.root)
            return
        if not status["can_stop"]:
            self._refresh_state_once()
            return
        self._pending_action = None
        self._pending_deadline = 0.0
        self._run_background("Stopping portal…", self._stop_service_blocking,
                             lambda result: self._finish_start_stop(result, "stop"))

    def _stop_service_blocking(self):
        ok, message = service_control.stop_service()
        if not ok:
            return False, message
        stopped, last_state = service_control.wait_for_service_state("stopped", timeout=20.0)
        if stopped:
            return True, "The portal server stopped."
        return False, "The portal service did not stop in time (state: %s)." % (last_state or "unknown")

    def _restart_portal(self, then=None):
        if self._busy:
            return
        status = self._live_status()
        self._status = status
        if status["key"] in ("not_installed", "needs_repair", "error"):
            self._prompt_install_service(then=then)
            return
        if not status["can_restart"]:
            return
        if then:
            self._set_pending(then)
        self._run_background("Restarting portal…", self._restart_blocking,
                             lambda result: self._finish_restart(result))

    def _restart_blocking(self):
        ok, message = service_control.restart_service(timeout=20.0)
        if not ok:
            return False, message
        started, last_state = service_control.wait_for_service_state("running", timeout=12.0)
        if started:
            return True, message
        return False, "The background service did not restart (state: %s)." % (last_state or "unknown")

    def _finish_restart(self, result):
        self._set_busy(None)
        ok, message = self._result_tuple(result)
        if not ok:
            self._pending_action = None
            self._pending_deadline = 0.0
            self._refresh_state_once()
            self.show_window()
            messagebox.showerror("Could not restart portal", message, parent=self.root)
            return
        self._refresh_state_once()

    def _open_portal(self):
        status = self._status or {}
        port = status.get("port") if status.get("installed_here") else self._configured_port()
        webbrowser.open(portal_url(_valid_port(port, self._configured_port())))

    def _open_portal_for_tray(self):
        status = self._live_status()
        if status["open_enabled"]:
            self._open_target("portal", status["port"])

    def _open_setup(self):
        if self._busy:
            return
        status = self._live_status()
        self._status = status
        if status["key"] == "running":
            self._open_target("setup", status["port"])
            return
        self._start("setup")

    def _tray_start(self):
        self._start("portal")

    def _tray_stop(self):
        self._stop_portal()

    def _tray_restart(self):
        self._restart_portal()

    def _show_confirm_dialog(self, title, heading, blocks, ok_text, cancel_text="Cancel"):
        self.show_window()
        dialog = tk.Toplevel(self.root)
        dialog.withdraw()
        dialog.title(title)
        apply_window_icon(dialog)
        dialog.configure(bg="#f4f5f7")
        dialog.resizable(False, False)
        dialog.transient(self.root)
        body = ttk.Frame(dialog, padding=(20, 16, 20, 14))
        body.pack(fill="both", expand=True)
        ttk.Label(body, text=heading, style="DialogTitle.TLabel", wraplength=540, justify="left").pack(anchor="w")
        for kind, text in blocks:
            if kind == "bullet":
                ttk.Label(body, text="•  " + text, style="DialogBody.TLabel", wraplength=520,
                          justify="left").pack(anchor="w", padx=(4, 0), pady=(5, 0))
            elif kind == "subhead":
                ttk.Label(body, text=text, style="DialogSub.TLabel").pack(anchor="w", pady=(10, 0))
            elif kind == "warning":
                box = tk.Frame(body, bg="#fff4e5", highlightbackground="#f0c36d", highlightthickness=1, padx=10, pady=8)
                box.pack(fill="x", pady=(10, 0))
                tk.Label(box, text=text, bg="#fff4e5", fg="#6b4500", font=("Segoe UI", 9),
                         wraplength=500, justify="left", anchor="w").pack(fill="x")
            else:
                ttk.Label(body, text=text, style="DialogBody.TLabel", wraplength=540,
                          justify="left").pack(anchor="w", pady=(7, 0))
        buttons = ttk.Frame(body)
        buttons.pack(fill="x", pady=(14, 0))
        result = {"ok": False}
        def accept():
            result["ok"] = True
            dialog.destroy()
        def cancel():
            dialog.destroy()
        ttk.Button(buttons, text=cancel_text, command=cancel).pack(side="right")
        ok_button = ttk.Button(buttons, text=ok_text, style="Primary.TButton", command=accept)
        ok_button.pack(side="right", padx=(0, 8))
        dialog.protocol("WM_DELETE_WINDOW", cancel)
        dialog.bind("<Escape>", lambda event: cancel())
        dialog.bind("<Return>", lambda event: accept())
        dialog.update_idletasks()
        width = max(580, dialog.winfo_reqwidth())
        height = dialog.winfo_reqheight()
        self.root.update_idletasks()
        parent_x, parent_y = self.root.winfo_rootx(), self.root.winfo_rooty()
        parent_w, parent_h = self.root.winfo_width(), self.root.winfo_height()
        x = parent_x + max(0, (parent_w - width) // 2)
        y = parent_y + max(0, (parent_h - height) // 2)
        screen_w, screen_h = dialog.winfo_screenwidth(), dialog.winfo_screenheight()
        x = max(0, min(x, screen_w - width - 10))
        y = max(0, min(y, screen_h - height - 40))
        dialog.geometry("+%d+%d" % (x, y))
        dialog.deiconify()
        dialog.grab_set()
        ok_button.focus_set()
        try:
            dialog.wait_window(dialog)
        finally:
            try:
                dialog.grab_release()
            except tk.TclError:
                pass
        return result["ok"]

    def _service_dialog_blocks(self, repair):
        blocks = [
            ("normal", "Windows will run the portal server as a background service that starts by "
                       "itself when the PC boots — even before anyone signs in."),
            ("subhead", "What you get"),
            ("bullet", "Starts automatically at boot and comes back by itself after power cuts or restarts."),
            ("bullet", "Keeps running when the Control Panel window is closed. A tray icon lets you open "
                       "it, start or stop the server, or quit."),
            ("bullet", "Restarts the portal server automatically once if it stops unexpectedly."),
            ("bullet", "Opens the portal's TCP port in Windows Firewall so this PC and other devices on the local "
                       "network can open it."),
            ("subhead", "Before you continue"),
            ("bullet", "Do not move or rename this Student Portal folder. The service is tied to this exact location:"),
            ("warning", "Current folder (do not move or rename it):\n" + str(self.home)),
            ("bullet", "If you move the folder later, open StudentPortalManager.exe from the new location "
                       "and click “Repair background service”."),
            ("bullet", "An administrator permission (UAC) prompt will appear next. Day-to-day Start, Stop, "
                       "and Quit from the tray do not need administrator permission."),
        ]
        if repair:
            blocks.append((
                "warning",
                "Repairing briefly stops any running portal service, updates the service to point to this "
                "folder and refreshes its permissions, restarts it, and refreshes the all-user tray startup entry.",
            ))
        return blocks

    def _prompt_install_service(self, then=None):
        if self._busy:
            return
        status = self._live_status()
        self._status = status
        repair = bool(status["service_exists"])
        title = "Repair background service" if repair else "Install background service"
        heading = "Repair the Student Portal background service?" if repair else "Make Student Portal a background service?"
        ok_text = "Repair service" if repair else "Install service"
        if not self._show_confirm_dialog(title, heading, self._service_dialog_blocks(repair), ok_text, "Cancel"):
            return
        if then:
            self._set_pending(then, PENDING_TIMEOUT_AFTER_SETUP)
        label = "Repairing background service…" if repair else "Installing background service…"
        self._run_service_setup("install", label, then=then)

    def _service_button_clicked(self):
        self._prompt_install_service()

    def _tray_service(self):
        self._prompt_install_service()

    def _run_service_setup(self, action, label, then=None):
        if self._busy:
            return
        def worker():
            return service_control.run_service_setup(self.home, action)
        def done(result):
            self._set_busy(None)
            if not isinstance(result, dict):
                result = {"cancelled": False, "code": -1, "message": str(result)}
            cancelled = bool(result.get("cancelled"))
            ok = (not cancelled) and result.get("code") == 0
            if not ok and then and self._pending_action == then:
                self._pending_action = None
                self._pending_deadline = 0.0
            if ok and self._pending_action:
                self._pending_deadline = time.time() + PENDING_TIMEOUT_AFTER_SETUP
            self._in_result_dialog = True
            try:
                self._refresh_state_once()
                self.show_window()
                if cancelled:
                    messagebox.showinfo("Administrator permission",
                                        "Administrator permission was cancelled. The background service was not changed.",
                                        parent=self.root)
                elif ok:
                    title = "Background service ready" if action == "install" else "Background service removed"
                    messagebox.showinfo(title, result.get("message") or "Done.", parent=self.root)
                else:
                    title = ("Background service setup failed" if action == "install"
                             else "Could not remove background service")
                    messagebox.showerror(title, result.get("message") or "The background service setup did not finish.",
                                         parent=self.root)
            finally:
                self._in_result_dialog = False
            self._refresh_state_once()
        self._run_background(label, worker, done)

    def _remove_service_clicked(self):
        if self._busy:
            return
        status = self._live_status()
        self._status = status
        if not status["service_exists"]:
            messagebox.showinfo("Background service", "No background service is installed.", parent=self.root)
            return
        blocks = [
            ("normal", "The portal server will be stopped, and the portal will no longer start automatically "
                       "when Windows boots. The Windows Firewall rule and the all-user tray startup entry are "
                       "removed too."),
            ("normal", "Your school data, accounts, settings, logos, and backups in the data folder are not touched."),
            ("warning", "Administrator permission (UAC) is required to remove the service. You can install it "
                        "again at any time."),
        ]
        if not self._show_confirm_dialog("Remove background service",
                                         "Remove the Student Portal background service?", blocks,
                                         "Remove service", "Cancel"):
            return
        self._pending_action = None
        self._pending_deadline = 0.0
        self._run_service_setup("uninstall", "Removing background service…")

    def _backup(self):
        database = self.data_dir / "portal.sqlite3"
        if not database.is_file():
            messagebox.showinfo("No portal database", "Start the portal and complete initial setup before creating a backup.", parent=self.root)
            return
        backup_dir = self.data_dir / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        target_path = backup_dir / ("portal-" + stamp + ".sqlite3")
        try:
            with sqlite3.connect(database) as source, sqlite3.connect(target_path) as target:
                source.backup(target)
            secret = self.data_dir / "secret_key.txt"
            if secret.is_file():
                shutil.copy2(secret, target_path.with_suffix(".secret_key.txt"))
        except (OSError, sqlite3.Error) as exc:
            messagebox.showerror("Backup failed", str(exc), parent=self.root)
            return
        messagebox.showinfo("Backup created", "Backup saved here:\n" + str(target_path) + "\n\nKeep the database and matching key file protected together.", parent=self.root)

    def _reset(self):
        if self._busy:
            return
        if not messagebox.askyesno("Factory reset", "This will permanently delete all portal accounts, records, programs, progress, branding settings, secret key, and backups. Continue?", icon="warning", parent=self.root):
            return
        answer = simpledialog.askstring("Confirm reset", "Type exactly RESET DATA (10 characters) to erase all portal data:", parent=self.root)
        if answer != "RESET DATA":
            messagebox.showinfo("Reset cancelled", "No portal data was removed.", parent=self.root)
            return
        status = self._live_status()
        self._status = status
        needs_stop = bool(status["installed_here"] and status["scm_state"] in TRAY_ACTIVE_STATES)
        target = self.data_dir.resolve()
        expected = (self.home / "data").resolve()
        if target != expected or target == self.home.resolve():
            messagebox.showerror("Reset blocked", "Safety check failed: the data folder is not the expected folder beside the portal.", parent=self.root)
            return
        self._pending_action = None
        self._pending_deadline = 0.0
        label = "Stopping portal for reset…" if needs_stop else "Resetting portal data…"
        self._run_background(label, lambda: self._reset_worker(needs_stop), self._finish_reset)

    def _reset_worker(self, needs_stop):
        if needs_stop:
            ok, message = service_control.stop_service()
            if not ok:
                return False, message
            stopped, last_state = service_control.wait_for_service_state("stopped", timeout=20.0)
            if not stopped:
                return False, "The portal service did not stop in time (state: %s)." % (last_state or "unknown")
        target = self.data_dir.resolve()
        expected = (self.home / "data").resolve()
        if target != expected or target == self.home.resolve():
            return False, "Reset blocked: safety check failed (unexpected data folder)."
        try:
            if target.exists():
                shutil.rmtree(target)
            target.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return False, str(exc)
        return True, "All portal data was removed."

    def _finish_reset(self, result):
        self._set_busy(None)
        ok, message = self._result_tuple(result)
        if not ok:
            self._refresh_state_once()
            self.show_window()
            messagebox.showerror("Reset failed", message, parent=self.root)
            return
        self._last_event_id = 0
        self._unresponsive_notified = False
        self._in_result_dialog = True
        try:
            self._load()
            self._apply_accent(self.color_var.get())
            self._refresh_state_once()
            self.show_window()
            messagebox.showinfo("Portal reset", "All portal data was removed. Configure the school details, start the portal, then open first-time administrator setup.", parent=self.root)
        finally:
            self._in_result_dialog = False
        self._refresh_state_once()

    def _open_tools(self):
        path = self.home / "tools"
        if path.is_dir():
            os.startfile(str(path))
        else:
            messagebox.showerror("Tools folder", "The tools folder was not found beside the portal.", parent=self.root)

    def _open_log(self):
        path = self.data_dir / "server.log"
        if path.is_file():
            os.startfile(str(path))
        else:
            messagebox.showinfo("Server log", "The log will appear here after the portal has been started.", parent=self.root)

    def _request_quit(self):
        if self._closing:
            return
        if self._busy:
            self.show_window()
            messagebox.showinfo("Please wait", "The current portal operation is still finishing. Try Quit again in a moment.", parent=self.root)
            return
        status = self._live_status()
        self._status = status
        needs_prompt = bool(
            (status["service_exists"] and status["scm_state"] in TRAY_ACTIVE_STATES)
            or (status["installed_here"] and status["key"] in
                ("running", "starting", "restarting", "unresponsive"))
        )
        if not needs_prompt:
            self._quit_now()
            return
        blocks = [
            ("normal", "The portal server is still running."),
            ("normal", "To remove the tray icon, the portal server must be stopped first. The background "
                       "service will start the portal again automatically the next time Windows starts."),
            ("warning", "Choose “Stop server & quit” to stop the portal server now and close the tray app."),
        ]
        if not self._show_confirm_dialog("Quit Student Portal", "Stop the portal server and quit?", blocks,
                                         "Stop server & quit", "Cancel"):
            return
        self._pending_action = None
        self._pending_deadline = 0.0
        self._run_background("Stopping server and quitting…", self._stop_service_blocking, self._finish_quit)

    def _finish_quit(self, result):
        self._set_busy(None)
        ok, message = self._result_tuple(result)
        if ok:
            self._quit_now()
            return
        self._refresh_state_once()
        self.show_window()
        messagebox.showerror("Could not stop portal",
                             "The portal server could not be stopped, so the tray icon was kept.\n\n" + message,
                             parent=self.root)

    def _quit_now(self):
        if self._closing:
            return
        self._closing = True
        self._health_stop.set()
        for after_id in list(self._after_ids):
            try:
                self.root.after_cancel(after_id)
            except Exception:
                pass
        self._after_ids.clear()
        icon = self._tray_icon
        self._tray_icon = None
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                pass
            thread = getattr(icon, "_thread", None)
            if thread is not None and thread.is_alive() and thread is not threading.current_thread():
                try:
                    thread.join(timeout=2.0)
                except Exception:
                    pass
        try:
            self.root.quit()
        except Exception:
            pass
        try:
            self.root.destroy()
        except Exception:
            pass


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    background = any(str(arg).lower() in ("--background", "--tray", "/background") for arg in args)
    mutex = show_event = None
    try:
        mutex, show_event = service_control.acquire_single_instance(show_existing=not background)
    except OSError as exc:
        try:
            error_root = tk.Tk()
            error_root.withdraw()
            apply_window_icon(error_root)
            messagebox.showerror("Student Portal", "Could not start the Student Portal tray app:\n\n%s" % exc, parent=error_root)
            error_root.destroy()
        except Exception:
            pass
        return 1
    if mutex is None:
        return 0
    root = tk.Tk()
    root.withdraw()
    try:
        PortalManager(root, show_event=show_event, start_hidden=background)
        root.mainloop()
    finally:
        service_control.release_single_instance(mutex, show_event)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
