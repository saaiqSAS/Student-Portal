"""Desktop control panel for configuring and operating a local school portal."""
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time
import webbrowser
from datetime import datetime
import tkinter as tk
from tkinter import colorchooser, filedialog, messagebox, simpledialog, ttk


DEFAULTS = {"school_name": "Your School", "primary_color": "#9900CC", "port": 8765,
            "logo_mark": "", "logo_full": ""}
IMAGE_TYPES = {".png", ".jpg", ".jpeg", ".webp", ".gif"}


def app_directory():
    if not getattr(sys, "frozen", False):
        return Path(__file__).resolve().parent
    executable_home = Path(sys.executable).resolve().parent
    # The GUI runtime is kept under runtime/, while data and tools sit beside
    # the small root launcher. Resolve the portable root from that layout.
    return executable_home.parent if executable_home.name.casefold() == "runtime" else executable_home


class PortalManager:
    def __init__(self, root):
        self.root = root
        self.home = app_directory()
        self.data_dir = self.home / "data"
        self.config_path = self.data_dir / "portal_settings.json"
        self.process = None
        self.logo_sources = {"logo_mark": "", "logo_full": ""}
        self.root.title("Student Portal · Control Panel")
        self.root.geometry("700x620")
        self.root.minsize(640, 560)
        self.root.configure(bg="#f4f5f7")
        self._style()
        self._load()
        self._apply_accent(self.color_var.get())
        self._build()
        self._refresh_state()
        self.root.protocol("WM_DELETE_WINDOW", self._close)

    def _style(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("TFrame", background="#f4f5f7")
        style.configure("Card.TFrame", background="#ffffff")
        style.configure("TLabel", background="#f4f5f7", foreground="#22252a", font=("Segoe UI", 10))
        style.configure("Card.TLabel", background="#ffffff", foreground="#22252a", font=("Segoe UI", 10))
        style.configure("Title.TLabel", background="#f4f5f7", foreground="#9900CC", font=("Segoe UI", 20, "bold"))
        style.configure("Sub.TLabel", background="#f4f5f7", foreground="#686d76", font=("Segoe UI", 10))
        style.configure("Section.TLabel", background="#ffffff", foreground="#30343a", font=("Segoe UI", 12, "bold"))
        style.configure("Footer.TLabel", background="#f4f5f7", foreground="#9900CC", font=("Segoe UI", 9, "bold"))
        style.configure("TButton", font=("Segoe UI", 9), padding=(9, 6))
        style.configure("Primary.TButton", font=("Segoe UI", 9, "bold"), padding=(10, 6), background="#9900CC", foreground="#ffffff")
        style.map("Primary.TButton", background=[("active", "#7800a0"), ("pressed", "#650086")], foreground=[("active", "#ffffff")])
        style.configure("SmallDanger.TButton", font=("Segoe UI", 9), padding=(7, 4), foreground="#9b3232")
        style.map("SmallDanger.TButton", foreground=[("active", "#7f2020")])
        style.configure("TEntry", padding=7)

    def _load(self):
        self.data_dir.mkdir(parents=True, exist_ok=True)
        try:
            saved = json.loads(self.config_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            saved = {}
        self.settings = dict(DEFAULTS)
        if isinstance(saved, dict):
            self.settings.update({key: saved.get(key, default) for key, default in DEFAULTS.items()})
        self.school_var = tk.StringVar(value=str(self.settings["school_name"]))
        self.color_var = tk.StringVar(value=str(self.settings["primary_color"]))
        self.port_var = tk.StringVar(value=str(self.settings["port"]))
        self.logo_vars = {key: tk.StringVar(value=self.settings.get(key, "")) for key in self.logo_sources}

    def _build(self):
        outer = ttk.Frame(self.root, padding=(18, 14, 18, 12))
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, text="Student Portal", style="Title.TLabel").pack(anchor="w")
        ttk.Label(outer, text="Configure your school portal, start it, and manage local data.", style="Sub.TLabel").pack(anchor="w", pady=(2, 9))

        status = ttk.Frame(outer, style="Card.TFrame", padding=(12, 7))
        status.pack(fill="x", pady=(0, 8))
        ttk.Label(status, text="SERVER", style="Card.TLabel", font=("Segoe UI", 9, "bold")).pack(side="left")
        self.status_var = tk.StringVar(value="Stopped")
        self.url_var = tk.StringVar(value="")
        ttk.Label(status, textvariable=self.status_var, style="Card.TLabel").pack(side="left", padx=(10, 0))
        ttk.Label(status, textvariable=self.url_var, style="Card.TLabel", foreground="#777").pack(side="right")

        card = ttk.Frame(outer, style="Card.TFrame", padding=13)
        card.pack(fill="x", pady=(0, 8))
        ttk.Label(card, text="School setup and appearance", style="Section.TLabel").grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 7))
        ttk.Label(card, text="School name", style="Card.TLabel").grid(row=1, column=0, sticky="w", pady=2)
        ttk.Entry(card, textvariable=self.school_var).grid(row=1, column=1, columnspan=3, sticky="ew", padx=(12, 0), pady=2)
        ttk.Label(card, text="Portal color", style="Card.TLabel").grid(row=2, column=0, sticky="w", pady=2)
        ttk.Entry(card, textvariable=self.color_var, width=14).grid(row=2, column=1, sticky="ew", padx=(12, 7), pady=2)
        ttk.Button(card, text="Choose color", command=self._choose_color).grid(row=2, column=2, sticky="w", pady=2)
        self.color_preview = tk.Label(card, text="  ", bg=self.color_var.get(), relief="solid", bd=1, width=4)
        self.color_preview.grid(row=2, column=3, sticky="e", padx=(6, 0), pady=2)
        ttk.Label(card, text="Server port", style="Card.TLabel").grid(row=3, column=0, sticky="w", pady=2)
        ttk.Entry(card, textvariable=self.port_var, width=14).grid(row=3, column=1, sticky="w", padx=(12, 0), pady=2)
        ttk.Label(card, text="Local PC only", style="Card.TLabel", foreground="#777").grid(row=3, column=2, sticky="w", padx=9)
        self._logo_row(card, 4, "School logo", "logo_mark")
        self._logo_row(card, 5, "Logo with name", "logo_full")
        ttk.Button(card, text="Save school settings", style="Primary.TButton", command=self._save).grid(row=6, column=1, columnspan=3, sticky="e", pady=(7, 0))
        card.columnconfigure(1, weight=1)
        card.columnconfigure(3, weight=1)

        actions = ttk.Frame(outer, style="Card.TFrame", padding=13)
        actions.pack(fill="x", pady=(0, 8))
        ttk.Label(actions, text="Portal", style="Section.TLabel").grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 7))
        ttk.Button(actions, text="Start portal", style="Primary.TButton", command=self._start).grid(row=1, column=0, sticky="ew", padx=(0, 8))
        ttk.Button(actions, text="Stop portal", command=self._stop).grid(row=1, column=1, sticky="ew", padx=4)
        ttk.Button(actions, text="Open portal", command=self._open_portal).grid(row=1, column=2, sticky="ew", padx=(8, 0))
        ttk.Button(actions, text="First-time administrator setup", command=self._open_setup).grid(row=2, column=0, columnspan=2, sticky="ew", padx=(0, 8), pady=(6, 0))
        ttk.Button(actions, text="Open server log", command=self._open_log).grid(row=2, column=2, sticky="ew", padx=(8, 0), pady=(6, 0))
        for column in range(3):
            actions.columnconfigure(column, weight=1)

        maintenance = ttk.Frame(outer, style="Card.TFrame", padding=13)
        maintenance.pack(fill="x")
        ttk.Label(maintenance, text="Maintenance", style="Section.TLabel").grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 7))
        ttk.Button(maintenance, text="Create backup", command=self._backup).grid(row=1, column=0, sticky="ew", padx=(0, 8))
        ttk.Button(maintenance, text="Factory reset…", style="SmallDanger.TButton", command=self._reset).grid(row=1, column=1, sticky="w", padx=4)
        ttk.Button(maintenance, text="Open tools folder", command=self._open_tools).grid(row=1, column=2, sticky="ew", padx=(8, 0))
        for column in range(3):
            maintenance.columnconfigure(column, weight=1)
        ttk.Label(outer, text="Portal files and records stay on this PC. For other devices, use an HTTPS reverse proxy.", style="Sub.TLabel", wraplength=650).pack(anchor="w", pady=(8, 0))
        ttk.Label(outer, text="Powered by saaiqSAS Student Portal", style="Footer.TLabel").pack(anchor="center", pady=(3, 0))

    def _logo_row(self, parent, row, title, key):
        ttk.Label(parent, text=title, style="Card.TLabel").grid(row=row, column=0, sticky="w", pady=4)
        ttk.Entry(parent, textvariable=self.logo_vars[key], state="readonly").grid(row=row, column=1, columnspan=2, sticky="ew", padx=(12, 7), pady=4)
        buttons = ttk.Frame(parent, style="Card.TFrame")
        buttons.grid(row=row, column=3, sticky="e", pady=4)
        ttk.Button(buttons, text="Choose…", command=lambda: self._choose_logo(key)).pack(side="left")
        ttk.Button(buttons, text="Clear", command=lambda: self.logo_vars[key].set("")).pack(side="left", padx=(5, 0))

    def _choose_color(self):
        chosen = colorchooser.askcolor(self.color_var.get(), parent=self.root, title="Choose portal accent color")
        if chosen and chosen[1]:
            self.color_var.set(chosen[1].upper())

    def _apply_accent(self, color):
        if len(color) != 7 or color[0] != "#" or any(c not in "0123456789abcdefABCDEF" for c in color[1:]):
            return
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
        path = filedialog.askopenfilename(parent=self.root, title="Choose a logo image", filetypes=[("Logo images", "*.png *.jpg *.jpeg *.webp *.gif"), ("All files", "*.*")])
        if path:
            self.logo_vars[key].set(path)

    def _save(self, quiet=False):
        was_running = bool(self.process and self.process.poll() is None)
        previous_port = int(self.settings.get("port", 8765))
        name = self.school_var.get().strip()
        color = self.color_var.get().strip()
        try:
            port = int(self.port_var.get().strip())
        except ValueError:
            messagebox.showerror("Check the port", "Enter a number from 1024 to 65535.", parent=self.root)
            return False
        if not name or len(name) > 100:
            messagebox.showerror("Check the school name", "Enter a school name of 1 to 100 characters.", parent=self.root)
            return False
        if len(color) != 7 or color[0] != "#" or any(c not in "0123456789abcdefABCDEF" for c in color[1:]):
            messagebox.showerror("Check the color", "Use a hex color such as #9900CC.", parent=self.root)
            return False
        if not 1024 <= port <= 65535:
            messagebox.showerror("Check the port", "Enter a port from 1024 to 65535.", parent=self.root)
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
        if was_running and previous_port != port:
            self._stop()
            if not quiet:
                messagebox.showinfo("Port changed", "Settings saved. Restarting the portal on port %s." % port, parent=self.root)
            self.root.after(150, self._start)
        if not quiet:
            if not was_running or previous_port == port:
                messagebox.showinfo("Saved", "School name and branding saved.", parent=self.root)
        self._refresh_state()
        return True

    def _url(self):
        try:
            port = int(self.port_var.get())
        except ValueError:
            port = int(self.settings.get("port", 8765))
        return "http://127.0.0.1:%s/" % port

    def _start(self):
        if self.process and self.process.poll() is None:
            self._open_portal()
            return
        if not self._save(quiet=True):
            return
        env = os.environ.copy()
        env["PORTAL_DATA_DIR"] = str(self.data_dir)
        env["PORTAL_PORT"] = str(self.settings["port"])
        log_path = self.data_dir / "server.log"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        try:
            self.log_handle = open(log_path, "a", encoding="utf-8", errors="replace")
            if getattr(sys, "frozen", False):
                server = self.home / "runtime" / "StudentPortalServer" / "StudentPortalServer.exe"
                if not server.is_file():
                    raise FileNotFoundError("StudentPortalServer.exe was not found in the StudentPortalServer folder.")
                command = [str(server)]
            else:
                python = self.home / ".venv" / "Scripts" / "python.exe"
                if not python.is_file():
                    python = Path(sys.executable)
                command = [str(python), str(self.home / "serve_portal.py")]
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            self.process = subprocess.Popen(command, cwd=self.home, env=env, stdout=self.log_handle,
                                            stderr=subprocess.STDOUT, creationflags=creationflags)
        except (OSError, FileNotFoundError) as exc:
            messagebox.showerror("Could not start portal", str(exc), parent=self.root)
            return
        self.status_var.set("Starting…")
        self.url_var.set(self._url())
        self.root.after(1800, self._startup_complete)
        self._refresh_state()

    def _startup_complete(self):
        if self.process and self.process.poll() is None:
            self._open_portal()
            return
        self.status_var.set("Stopped")
        log_path = self.data_dir / "server.log"
        try:
            recent_log = "\n".join(log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-24:])
        except OSError:
            recent_log = "The server log could not be read."
        self._stop()
        messagebox.showerror("Portal server stopped", "The server exited during startup. Recent server log:\n\n" + recent_log[-5000:], parent=self.root)

    def _stop(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=4)
        self.process = None
        if getattr(self, "log_handle", None):
            self.log_handle.close()
            self.log_handle = None
        self.status_var.set("Stopped")
        self._refresh_state()

    def _open_portal(self):
        webbrowser.open(self._url())

    def _open_setup(self):
        if not self.process or self.process.poll() is not None:
            self._start()
            self.root.after(2600, lambda: webbrowser.open(self._url() + "setup/"))
        else:
            webbrowser.open(self._url() + "setup/")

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
        if not messagebox.askyesno("Factory reset", "This will permanently delete all portal accounts, records, programs, progress, branding settings, secret key, and backups. Continue?", icon="warning", parent=self.root):
            return
        answer = simpledialog.askstring("Confirm reset", "Type exactly RESET DATA (10 characters) to erase all portal data:", parent=self.root)
        if answer != "RESET DATA":
            messagebox.showinfo("Reset cancelled", "No portal data was removed.", parent=self.root)
            return
        self._stop()
        target = self.data_dir.resolve()
        expected = (self.home / "data").resolve()
        if target != expected or target == self.home.resolve():
            messagebox.showerror("Reset blocked", "Safety check failed: the data folder is not the expected folder beside the portal.", parent=self.root)
            return
        try:
            if target.exists():
                shutil.rmtree(target)
            target.mkdir(parents=True, exist_ok=True)
            self._load()
            messagebox.showinfo("Portal reset", "All portal data was removed. Configure the school details, start the portal, then open first-time administrator setup.", parent=self.root)
        except OSError as exc:
            messagebox.showerror("Reset failed", str(exc), parent=self.root)
        self._refresh_state()

    def _open_tools(self):
        path = self.home / "tools"
        if not path.is_dir() and not getattr(sys, "frozen", False):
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

    def _refresh_state(self):
        if getattr(self, "process", None) and self.process.poll() is None:
            self.status_var.set("Running")
            self.url_var.set(self._url())
        elif hasattr(self, "status_var"):
            self.status_var.set("Stopped")
            self.url_var.set(self._url())
        self.root.after(1200, self._refresh_state)

    def _close(self):
        self._stop()
        self.root.destroy()


def main():
    root = tk.Tk()
    PortalManager(root)
    root.mainloop()


if __name__ == "__main__":
    main()
