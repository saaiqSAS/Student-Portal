# Student Portal

![Student Portal application icon](source/imgs/icon-512.png)

Launch `StudentPortalManager.exe` from this folder. It is a small launcher that runs the readable `start_portal_gui.bat` next to it. The batch file starts the bundled desktop control panel and system tray app. The control panel configures the school's name, two optional logo styles, accent color, and local server port. It also installs and manages the background Windows service, starts/stops the portal, opens initial administrator setup, creates backups, opens the tools folder, and performs a guarded factory reset.

## Background service and tray icon

The portal server is designed to run under a real Windows service named **SaaiqSAS Student Portal** (`SaaiqSASStudentPortal`), so it can start when the PC boots before anyone signs in and keep running when the Control Panel window is closed. Use **Install background service…** in the Control Panel, or choose Start portal and confirm the prompt. The first install, repair, or removal shows what will happen and then asks for administrator permission (UAC) once. Daily Start, Stop, Restart, Open Student Portal, and Quit do not ask for administrator permission.

- The service is set to start automatically at boot and runs the bundled server on all network interfaces (`0.0.0.0`) using the port saved in the Control Panel, so the portal opens at `http://<this PC's IP>:<port>/` from this PC and from other devices on the local network.
- The service and the installer keep a Windows Firewall inbound rule named **SaaiqSAS Student Portal** open for the saved TCP port (updated automatically when the port changes, and removed with **Remove background service…**), so other devices on the network are not blocked.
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
- `source/imgs/` contains the app icons (`icon-32.*` and `icon-512.*`). The build embeds them into every EXE (launcher, Control Panel, server, service, and setup helper), the Control Panel title-bar and taskbar icon, the default website favicon, and the default logo shown before a school uploads its own. Once configured, the school's mark replaces the default website favicon and touch icon.
- `source/` contains the editable Python/Django project, the Python control-panel source (`manager.py`, `service_control.py`), the C# service and setup sources (`source/service/`), the small C# launcher source, templates, static files, requirements, and build scripts.
- `tools/` contains the packaged reset and launch helper scripts.
- `data/` is created beside the EXE and holds the live database, secret key, school settings, logos, logs, state files, and backups. Keep it protected.

## First launch

1. Open the manager EXE.
2. Enter a school name and set the optional school logo, full-name logo, accent color, and server port (any free port from 1 to 65535, including port 80). Save the settings.
3. Select **Install background service…** (or select **Start portal** and confirm the install prompt). Approve the UAC prompt once.
4. Select **Start portal** if the service is not already running, then **First-time administrator setup**.
5. Create the initial administrator account and sign in.

When the server first opens a new database, it adds the 16 school grades with their key stages and the 24 school subjects from `source/portal/data/default_curriculum.json`. The seed command only creates missing entries, so removed or edited entries stay as configured. **Grades & subjects** shows table lists: add a grade with its subjects, open a grade to review or change its subject list, and add or remove subjects. Remove actions ask for confirmation and take records out of active use without deleting historical data.

Use **Create backup** to write a consistent SQLite database backup and matching key file under `data/backups`. Use **Factory reset** only when you intend to permanently remove portal accounts, records, settings, logos, keys, and backups.

## Students and academic years

Administrators and Student Affairs staff manage the student list under **Students**. Both can add and edit current-year records, assign students to classes, and import a CSV roster to add or update records. CSV imports match by index, ID number, or login email; use the headers in **Export student list**, and `YYYY-MM-DD` dates. A temporary password is needed only when an import creates a new portal login.

The **Teacher list** is the master directory for staff accounts. Administrators and Human Resources can search the list and open **Add teacher** to create a staff account, import teachers from CSV, or download the sample CSV with all import headers (`email,full_name,id_card_no,grade,class_name,subjects`). Separate multiple subjects with `|`. New teachers need a full name, ID card number, email, temporary password, one or more classes chosen from the class list, and subjects. Check **Administrative Office Staff** to skip classes and subjects and automatically give that person Student Affairs access. Existing staff roles are retained when their teaching assignments are updated.

Administrators manage the **Senior Management Team**, **Student Affairs**, and **Human Resources** lists by selecting staff already in the master directory; these tables live together under **Staff role lists**. SMT members are assigned a position (Principal, Deputy Principal, Administrator, or Leading Teacher) and open the SMT dashboard at sign-in. Student Affairs members open the Student Affairs dashboard. Human Resources members can access only the teacher list and SMT list (plus sign-in, sign-out, and password change). Administrator accounts can manage all lists. The administrator's top-bar role preview changes only the visible sidebar, not account permissions. Each staff account has one active portal role; moving a person to another list changes their access role.

Administrators and Student Affairs staff manage year-specific classes under **Classes**, shown as a grid of class cards grouped by grade. Open a class to add, move, or remove students; removal preserves the student's grade and enrollment history. Administrators manage teacher assignments from the class page, while the teacher table shows each staff member's assignments. A student's grade/class fields stay linked to the chosen class, and changing a student's class in their record immediately moves them in the class list. Student Affairs accounts can manage student and class records without access to administrator settings.

Every student, class, program, and teaching assignment belongs to an **academic year**, managed under **Academic years**. The current year is shown by default throughout the portal. **Move to a new academic year** creates the next year and makes it current, with checkboxes to choose which students (optionally promoted to the next grade), programs, and teaching assignments carry over. Class definitions are copied into the new year; carried students are copied as new records and assigned to their matching new-year class unless promoted. The originals stay unchanged. Progress, progress history, and enrollment history never carry over, so each new year starts with fresh progress. Older years remain available through the academic-year selector for review and are read-only.

## Rebuilding from source

Install 64-bit Python 3.12 or newer. Run `source/tools/setup_windows.bat` once, then `source/tools/build_portable.bat`. The build installs the requirements (including the tray dependencies `pystray` and `Pillow`), updates both root launcher files, the GUI/tray runtime, the server runtime, and both service EXEs while preserving the root `data` folder. Icons from `source/imgs` are embedded into the EXEs and copied into the website's default favicon/logo assets by `collectstatic`; edit those image files and rebuild to change them. The editable GUI implementation remains in `source/manager.py`, the service/SCM helper in `source/service_control.py`, the C# service and setup helper in `source/service/`, the tiny Windows launcher in `source/launcher.cs`, and the batch handoff in `source/start_portal_gui.bat`. Building also needs the .NET Framework 4.x C# compiler, normally available with Windows developer tools. After building or moving the portable folder, re-run the Control Panel's install/repair action if the service was already installed.

The server listens on all network interfaces (`0.0.0.0`) on the configured port, and the Control Panel opens the portal using this PC's LAN IP address. Django accepts any host name or IP by default (`PORTAL_ALLOWED_HOSTS=*`) so the portal works at `http://<this PC's IP>:<port>/` from other devices on the local network; set `PORTAL_ALLOWED_HOSTS` to restrict that. The service and installer add the Windows Firewall inbound rule **SaaiqSAS Student Portal** for the TCP port. Traffic is plain HTTP, so use the portal only on a trusted local network; for internet access, place it behind a TLS reverse proxy and configure HTTPS settings. A third-party firewall may still need its own rule for the port.

The portal stores student and account records in SQLite. Passwords use Django password hashes. Database backups and the secret key are not encrypted by the portal; protect them with Windows access controls and drive encryption.
