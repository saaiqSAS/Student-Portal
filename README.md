# Student Portal

Launch `StudentPortalManager.exe` from this folder. It is a small launcher that runs the readable `start_portal_gui.bat` next to it. The batch file starts the bundled desktop control panel. The control panel configures the school's name, two optional logo styles, accent color, and local server port. It also starts/stops the portal, opens initial administrator setup, creates backups, opens the tools folder, and performs a guarded factory reset.

## Project layout

- `StudentPortalManager.exe` is the small desktop launcher.
- `start_portal_gui.bat` is the editable handoff script the launcher runs.
- `runtime/StudentPortalControlPanel.exe` is the bundled GUI runtime launched by the batch file.
- `runtime/StudentPortalServer/` contains the bundled local web server runtime required by the control panel.
- `source/` contains the editable Python/Django project, the Python control-panel source, the small C# launcher source, templates, static files, requirements, and build scripts.
- `tools/` contains the packaged reset and launch helper scripts.
- `data/` is created beside the EXE and holds the live database, secret key, school settings, logos, logs, and backups. Keep it protected.

## First launch

1. Open the manager EXE.
2. Enter a school name and set the optional school logo, full-name logo, accent color, and server port. Save the settings.
3. Select **Start portal**, then **First-time administrator setup**.
4. Create the initial administrator account and sign in.

When the server first opens a new database, it adds the 16 school grades with their key stages and the 24 school subjects from `source/portal/data/default_curriculum.json`. The seed command only creates missing entries, so removed or edited entries stay as configured. Administrators can add, remove from active use, and restore grades and subjects in **Grades & subjects**. Grade/subject links remain an explicit administrator choice.

Use **Create backup** to write a consistent SQLite database backup and matching key file under `data/backups`. Use **Factory reset** only when you intend to permanently remove portal accounts, records, settings, logos, keys, and backups.

## Students and academic years

Administrators manage student records under **Students**. **Add student** creates a record with the school's full student details (index, ID/birth certificate number, date of birth, English and Dhivehi names, parent details, addresses, sex, contact number, previous school, admission date, house, atoll, island, registered grade, transfers and leaving details, grade and class). A portal login is optional: entering an email and temporary password creates a linked student account, and existing records without a login can add one later. Importing a student list as CSV and changing an account role to Student also create records in the current academic year.

Every student, program, and teaching assignment belongs to an **academic year**, managed under **Academic years**. The current year is shown by default throughout the portal. **Move to a new academic year** creates the next year and makes it current, with checkboxes to choose which students (optionally promoted to the next grade), programs, and teaching assignments carry over. Carried students are copied as new records in the new year; the originals stay unchanged. Progress, progress history, and enrollment history never carry over, so each new year starts with fresh progress. Older years remain available through the academic-year selector for review and are read-only.

## Rebuilding from source

Install 64-bit Python 3.12 or newer. Run `source/tools/setup_windows.bat` once, then `source/tools/build_portable.bat`. The build updates both root launcher files and the GUI and server runtimes while preserving the root `data` folder. The editable GUI implementation remains in `source/manager.py`, the tiny Windows launcher in `source/launcher.cs`, and the batch handoff in `source/start_portal_gui.bat`. Building also needs the .NET Framework 4.x C# compiler, normally available with Windows developer tools.

The server listens on `127.0.0.1` by default. For access from other school devices, put it behind a TLS reverse proxy and configure Django's trusted hosts and HTTPS settings. Do not expose the plain HTTP port directly to the LAN or internet.

The portal stores student and account records in SQLite. Passwords use Django password hashes. Database backups and the secret key are not encrypted by the portal; protect them with Windows access controls and drive encryption.
