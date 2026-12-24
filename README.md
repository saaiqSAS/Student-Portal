# Student Portal

Launch `StudentPortalManager.exe` from this folder. It is a small launcher that runs the readable `start_portal_gui.bat` next to it. The batch file starts the bundled desktop control panel and system tray app. The control panel configures the school's name, two optional logo styles, accent color, and local server port. It also installs and manages the background Windows service, starts/stops the portal, opens initial administrator setup, creates backups, opens the tools folder, and performs a guarded factory reset.

## Background service and tray icon

The portal server is designed to run under a real Windows service named **SaaiqSAS Student Portal** (`SaaiqSASStudentPortal`), so it can start when the PC boots before anyone signs in and keep running when the Control Panel window is closed. Use **Install background service…** in the Control Panel, or choose Start portal and confirm the prompt. The first install, repair, or removal shows what will happen and then asks for administrator permission (UAC) once. Daily Start, Stop, Restart, Open Student Portal, and Quit do not ask for administrator permission.

- The service is set to start automatically at boot and runs the bundled server on `127.0.0.1` using the port saved in the Control Panel.
- The installer also adds a `--background` tray startup entry for all users, so a tray icon appears after any user signs in. The tray icon is always visible while the tray app runs: accent colour while the portal is running, amber while starting/stopping/restarting, and grey with a red badge when the service is not installed, stopped, failed, or not responding.
- Closing the Control Panel hides it to the tray; it never stops the server.
- Tray menu: **Status**, **Open Student Portal**, **Open Control Panel** (also the default click), **Start Portal Server**, **Stop Portal Server**, **Restart Portal Server**, and **Quit**. Double-clicking or single-clicking the tray icon opens the Control Panel. The menu also offers **Install/Repair Background Service…** when needed. Only one tray app runs per Windows session; launching the Control Panel again brings the existing one forward.
- If the server crashes, the service restarts it automatically once and notifies you. If it fails again, the service stops retrying, saves a `failed` state, and the tray icon and notification show the failure and error; choosing Start Portal Server resets the retry budget. Port or school-setting changes made while running restart the service on the new settings.
- **Quit** from the tray: if the server is running, a dialog offers **Stop server & quit** or **Cancel**; if it is already stopped, Quit closes the tray immediately. Quitting stops the tray and removes its icon, and stopping the server leaves the service ready to start again automatically at the next Windows boot.
- **Do not move or rename this folder.** The service is tied to the exact folder path. If you move the folder, open `StudentPortalManager.exe` from the new location and choose **Repair background service…** (one UAC prompt) to point the service and tray startup entry at the new folder. **Remove background service…** stops and removes the service and tray startup entry without deleting portal data.

## Project layout

- `StudentPortalManager.exe` is the small desktop launcher.
- `start_portal_gui.bat` is the editable handoff script the launcher runs.
- `runtime/StudentPortalControlPanel.exe` is the bundled GUI and tray runtime launched by the batch file or the all-user startup entry.
- `runtime/StudentPortalService.exe` is the Windows service host and supervisor that starts and monitors the portal server.
- `runtime/StudentPortalServiceSetup.exe` is the elevated helper used by the Control Panel to install, repair, or remove the service.
- `runtime/StudentPortalServer/` contains the bundled local web server runtime required by the service/control panel.
- `source/imgs/` contains the app icons (`icon-32.*` and `icon-512.*`). The build embeds them into every EXE (launcher, Control Panel, server, service, and setup helper), the Control Panel window icon, the default website favicon, and the default logo shown before a school uploads its own.
- `source/` contains the editable Python/Django project, the Python control-panel source (`manager.py`, `service_control.py`), the C# service and setup sources (`source/service/`), the small C# launcher source, templates, static files, requirements, and build scripts.
- `tools/` contains the packaged reset and launch helper scripts.
- `data/` is created beside the EXE and holds the live database, secret key, school settings, logos, logs, state files, and backups. Keep it protected.

## First launch

1. Open the manager EXE.
2. Enter a school name and set the optional school logo, full-name logo, accent color, and server port. Save the settings.
3. Select **Install background service…** (or select **Start portal** and confirm the install prompt). Approve the UAC prompt once.
4. Select **Start portal** if the service is not already running, then **First-time administrator setup**.
5. Create the initial administrator account and sign in.

When the server first opens a new database, it adds the 16 school grades with their key stages and the 24 school subjects from `source/portal/data/default_curriculum.json`. The seed command only creates missing entries, so removed or edited entries stay as configured. Administrators can add, remove from active use, and restore grades and subjects in **Grades & subjects**. Grade/subject links remain an explicit administrator choice.

Use **Create backup** to write a consistent SQLite database backup and matching key file under `data/backups`. Use **Factory reset** only when you intend to permanently remove portal accounts, records, settings, logos, keys, and backups.

## Students and academic years

Administrators manage student records under **Students**. **Add student** creates a record with the school's full student details (index, ID/birth certificate number, date of birth, English and Dhivehi names, parent details, addresses, sex, contact number, previous school, admission date, house, atoll, island, registered grade, transfers and leaving details, grade and class). A portal login is optional: entering an email and temporary password creates a linked student account, and existing records without a login can add one later. Importing a student list as CSV and changing an account role to Student also create records in the current academic year.

Every student, program, and teaching assignment belongs to an **academic year**, managed under **Academic years**. The current year is shown by default throughout the portal. **Move to a new academic year** creates the next year and makes it current, with checkboxes to choose which students (optionally promoted to the next grade), programs, and teaching assignments carry over. Carried students are copied as new records in the new year; the originals stay unchanged. Progress, progress history, and enrollment history never carry over, so each new year starts with fresh progress. Older years remain available through the academic-year selector for review and are read-only.

## Rebuilding from source

Install 64-bit Python 3.12 or newer. Run `source/tools/setup_windows.bat` once, then `source/tools/build_portable.bat`. The build installs the requirements (including the tray dependencies `pystray` and `Pillow`), updates both root launcher files, the GUI/tray runtime, the server runtime, and both service EXEs while preserving the root `data` folder. Icons from `source/imgs` are embedded into the EXEs and copied into the website's default favicon/logo assets by `collectstatic`; edit those image files and rebuild to change them. The editable GUI implementation remains in `source/manager.py`, the service/SCM helper in `source/service_control.py`, the C# service and setup helper in `source/service/`, the tiny Windows launcher in `source/launcher.cs`, and the batch handoff in `source/start_portal_gui.bat`. Building also needs the .NET Framework 4.x C# compiler, normally available with Windows developer tools. After building or moving the portable folder, re-run the Control Panel's install/repair action if the service was already installed.

The server listens on `127.0.0.1` by default. For access from other school devices, put it behind a TLS reverse proxy and configure Django's trusted hosts and HTTPS settings. Do not expose the plain HTTP port directly to the LAN or internet.

The portal stores student and account records in SQLite. Passwords use Django password hashes. Database backups and the secret key are not encrypted by the portal; protect them with Windows access controls and drive encryption.
