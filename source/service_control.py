"""Windows Service Control Manager, single-instance, and elevation helpers.

Used by the Control Panel / tray app to control the background Windows
service that hosts the Student Portal server. Only standard library ctypes is
required at runtime.
"""
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import tempfile
import time


SERVICE_NAME = "SaaiqSASStudentPortal"
SERVICE_DISPLAY_NAME = "SaaiqSAS Student Portal"
SERVICE_DESCRIPTION = (
    "Runs the saaiqSAS Student Portal server in the background when Windows "
    "starts, before any user signs in. Managed from the Student Portal tray icon."
)

SC_MANAGER_CONNECT = 0x0001
SERVICE_QUERY_CONFIG = 0x0001
SERVICE_QUERY_STATUS = 0x0004
SERVICE_START = 0x0010
SERVICE_STOP = 0x0020
SERVICE_CONTROL_STOP = 1
SERVICE_CONTROL_INTERROGATE = 4
ACTIVE_SERVICE_STATES = {
    "running", "start_pending", "stop_pending", "continue_pending", "pause_pending", "paused",
}

STATE_NAMES = {
    1: "stopped",
    2: "start_pending",
    3: "stop_pending",
    4: "running",
    5: "continue_pending",
    6: "pause_pending",
    7: "paused",
}

ERROR_SERVICE_DOES_NOT_EXIST = 1060
ERROR_SERVICE_ALREADY_RUNNING = 1056
ERROR_SERVICE_NOT_ACTIVE = 1062
ERROR_SERVICE_CANNOT_ACCEPT_CTRL = 1061
ERROR_CANCELLED = 1223

WAIT_OBJECT_0 = 0
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
STILL_ACTIVE = 259


class SERVICE_STATUS(ctypes.Structure):
    _fields_ = [
        ("dwServiceType", wintypes.DWORD),
        ("dwCurrentState", wintypes.DWORD),
        ("dwControlsAccepted", wintypes.DWORD),
        ("dwWin32ExitCode", wintypes.DWORD),
        ("dwServiceSpecificExitCode", wintypes.DWORD),
        ("dwCheckPoint", wintypes.DWORD),
        ("dwWaitHint", wintypes.DWORD),
    ]


class SERVICE_STATUS_PROCESS(ctypes.Structure):
    _fields_ = [
        ("dwServiceType", wintypes.DWORD),
        ("dwCurrentState", wintypes.DWORD),
        ("dwControlsAccepted", wintypes.DWORD),
        ("dwWin32ExitCode", wintypes.DWORD),
        ("dwServiceSpecificExitCode", wintypes.DWORD),
        ("dwCheckPoint", wintypes.DWORD),
        ("dwWaitHint", wintypes.DWORD),
        ("dwProcessId", wintypes.DWORD),
        ("dwServiceFlags", wintypes.DWORD),
    ]


class QUERY_SERVICE_CONFIGW(ctypes.Structure):
    _fields_ = [
        ("dwServiceType", wintypes.DWORD),
        ("dwStartType", wintypes.DWORD),
        ("dwErrorControl", wintypes.DWORD),
        ("lpBinaryPathName", wintypes.LPWSTR),
        ("lpLoadOrderGroup", wintypes.LPWSTR),
        ("dwTagId", wintypes.DWORD),
        ("lpDependencies", wintypes.LPWSTR),
        ("lpServiceStartName", wintypes.LPWSTR),
        ("lpDisplayName", wintypes.LPWSTR),
    ]


class SHELLEXECUTEINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("fMask", wintypes.ULONG),
        ("hwnd", wintypes.HWND),
        ("lpVerb", wintypes.LPCWSTR),
        ("lpFile", wintypes.LPCWSTR),
        ("lpParameters", wintypes.LPCWSTR),
        ("lpDirectory", wintypes.LPCWSTR),
        ("nShow", ctypes.c_int),
        ("hInstApp", wintypes.HINSTANCE),
        ("lpIDList", ctypes.c_void_p),
        ("lpClass", wintypes.LPCWSTR),
        ("hkeyClass", wintypes.HKEY),
        ("dwHotKey", wintypes.DWORD),
        ("hIconOrMonitor", wintypes.HANDLE),
        ("hProcess", wintypes.HANDLE),
    ]


advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)

advapi32.OpenSCManagerW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
advapi32.OpenSCManagerW.restype = wintypes.SC_HANDLE
advapi32.OpenServiceW.argtypes = [wintypes.SC_HANDLE, wintypes.LPCWSTR, wintypes.DWORD]
advapi32.OpenServiceW.restype = wintypes.SC_HANDLE
advapi32.CloseServiceHandle.argtypes = [wintypes.SC_HANDLE]
advapi32.CloseServiceHandle.restype = wintypes.BOOL
advapi32.QueryServiceStatusEx.argtypes = [
    wintypes.SC_HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
]
advapi32.QueryServiceStatusEx.restype = wintypes.BOOL
advapi32.QueryServiceConfigW.argtypes = [
    wintypes.SC_HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
]
advapi32.QueryServiceConfigW.restype = wintypes.BOOL
advapi32.StartServiceW.argtypes = [wintypes.SC_HANDLE, wintypes.DWORD, ctypes.c_void_p]
advapi32.StartServiceW.restype = wintypes.BOOL
advapi32.ControlService.argtypes = [
    wintypes.SC_HANDLE, wintypes.DWORD, ctypes.POINTER(SERVICE_STATUS),
]
advapi32.ControlService.restype = wintypes.BOOL

kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.CreateMutexW.restype = wintypes.HANDLE
kernel32.CreateEventW.argtypes = [
    ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR,
]
kernel32.CreateEventW.restype = wintypes.HANDLE
kernel32.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.OpenEventW.restype = wintypes.HANDLE
kernel32.SetEvent.argtypes = [wintypes.HANDLE]
kernel32.SetEvent.restype = wintypes.BOOL
kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
kernel32.WaitForSingleObject.restype = wintypes.DWORD
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL
kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
kernel32.GetExitCodeProcess.restype = wintypes.BOOL
kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
kernel32.WaitForSingleObject.restype = wintypes.DWORD
kernel32.GetLastError.restype = wintypes.DWORD

shell32.IsUserAnAdmin.argtypes = []
shell32.IsUserAnAdmin.restype = wintypes.BOOL
shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(SHELLEXECUTEINFOW)]
shell32.ShellExecuteExW.restype = wintypes.BOOL

MUTEX_NAME = "Local\\SaaiqSASStudentPortalTray"
SHOW_EVENT_NAME = "Local\\SaaiqSASStudentPortalShowWindow"
EVENT_MODIFY_STATE = 0x0002
ERROR_ALREADY_EXISTS = 183


def win_error_message(code=None):
    """Return a readable message for a Windows error code."""
    if code is None:
        code = ctypes.get_last_error()
    try:
        return ctypes.FormatError(code).strip() or f"Windows error {code}"
    except Exception:
        return f"Windows error {code}"


def is_admin():
    try:
        return bool(shell32.IsUserAnAdmin())
    except Exception:
        return False


def expected_service_exe(app_home):
    return Path(app_home) / "runtime" / "StudentPortalService.exe"


def setup_helper_exe(app_home):
    return Path(app_home) / "runtime" / "StudentPortalServiceSetup.exe"


def _normalize_path(value):
    text = (value or "").strip()
    if text.startswith('"') and text.endswith('"') and len(text) >= 2:
        text = text[1:-1]
    try:
        return os.path.normcase(os.path.normpath(text))
    except (OSError, ValueError):
        return os.path.normcase(text)


def acquire_single_instance(show_existing=True):
    """Ensure one tray app per Windows session.

    Returns (mutex_handle, show_event_handle) for the first instance. If an
    instance is already running, signals it to show its window (when
    show_existing is True) and returns (None, None).
    """
    kernel32.SetLastError(0)
    mutex = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    error = ctypes.get_last_error()
    if not mutex:
        raise OSError(error, win_error_message(error))
    if error == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(mutex)
        if show_existing:
            # The background instance may still be starting (especially right
            # after sign-in), so give its show event time to appear.
            deadline = time.time() + 12.0
            while time.time() < deadline:
                event = kernel32.OpenEventW(EVENT_MODIFY_STATE, False, SHOW_EVENT_NAME)
                if event:
                    kernel32.SetEvent(event)
                    kernel32.CloseHandle(event)
                    break
                time.sleep(0.1)
        return None, None
    kernel32.SetLastError(0)
    show_event = kernel32.CreateEventW(None, False, False, SHOW_EVENT_NAME)
    if not show_event:
        error = ctypes.get_last_error()
        kernel32.CloseHandle(mutex)
        raise OSError(error, win_error_message(error))
    return mutex, show_event


def show_event_requested(show_event):
    if not show_event:
        return False
    return kernel32.WaitForSingleObject(show_event, 0) == WAIT_OBJECT_0


def release_single_instance(mutex, show_event):
    for handle in (show_event, mutex):
        if handle:
            try:
                kernel32.CloseHandle(handle)
            except Exception:
                pass


def _query_status(service_handle):
    status = SERVICE_STATUS_PROCESS()
    needed = wintypes.DWORD(0)
    ok = advapi32.QueryServiceStatusEx(
        service_handle, 0, ctypes.byref(status), ctypes.sizeof(status), ctypes.byref(needed),
    )
    if not ok:
        return None
    return status


def query_service(app_home, service_name=SERVICE_NAME):
    """Return a snapshot of the background service installation and state."""
    expected = expected_service_exe(app_home)
    result = {
        "name": service_name,
        "exists": False,
        "installed_here": False,
        "state": "not_installed",
        "state_code": 0,
        "pid": 0,
        "bin_path": "",
        "expected_path": str(expected),
        "start_type": 0,
        "error": "",
    }
    scm = advapi32.OpenSCManagerW(None, None, SC_MANAGER_CONNECT)
    if not scm:
        code = ctypes.get_last_error()
        result["error"] = win_error_message(code)
        return result
    try:
        service = advapi32.OpenServiceW(
            scm, service_name, SERVICE_QUERY_STATUS | SERVICE_QUERY_CONFIG,
        )
        if not service:
            code = ctypes.get_last_error()
            if code != ERROR_SERVICE_DOES_NOT_EXIST:
                result["error"] = win_error_message(code)
            return result
        try:
            result["exists"] = True
            status = _query_status(service)
            if status is not None:
                result["state_code"] = int(status.dwCurrentState)
                result["state"] = STATE_NAMES.get(int(status.dwCurrentState), "unknown")
                result["pid"] = int(status.dwProcessId)
            size_needed = wintypes.DWORD(0)
            advapi32.QueryServiceConfigW(service, None, 0, ctypes.byref(size_needed))
            if size_needed.value:
                buffer = ctypes.create_string_buffer(size_needed.value)
                ctypes.set_last_error(0)
                if advapi32.QueryServiceConfigW(
                    service, buffer, size_needed.value, ctypes.byref(size_needed),
                ):
                    config = QUERY_SERVICE_CONFIGW.from_buffer(buffer)
                    result["bin_path"] = config.lpBinaryPathName or ""
                    result["start_type"] = int(config.dwStartType)
                else:
                    error = ctypes.get_last_error()
                    if error:
                        result["error"] = win_error_message(error)
            if result["bin_path"]:
                result["installed_here"] = (
                    _normalize_path(result["bin_path"]) == _normalize_path(str(expected))
                )
        finally:
            advapi32.CloseServiceHandle(service)
    finally:
        advapi32.CloseServiceHandle(scm)
    return result


def query_service_state(service_name=SERVICE_NAME):
    """Query only the service state for polling loops."""
    result = {"exists": False, "state": "not_installed", "state_code": 0, "pid": 0, "error": ""}
    scm = advapi32.OpenSCManagerW(None, None, SC_MANAGER_CONNECT)
    if not scm:
        result["error"] = win_error_message(ctypes.get_last_error())
        return result
    try:
        service = advapi32.OpenServiceW(scm, service_name, SERVICE_QUERY_STATUS)
        if not service:
            code = ctypes.get_last_error()
            if code != ERROR_SERVICE_DOES_NOT_EXIST:
                result["error"] = win_error_message(code)
            return result
        try:
            result["exists"] = True
            status = _query_status(service)
            if status is None:
                result["error"] = win_error_message(ctypes.get_last_error())
            else:
                result["state_code"] = int(status.dwCurrentState)
                result["state"] = STATE_NAMES.get(int(status.dwCurrentState), "unknown")
                result["pid"] = int(status.dwProcessId)
        finally:
            advapi32.CloseServiceHandle(service)
    finally:
        advapi32.CloseServiceHandle(scm)
    return result


def wait_for_service_state(wanted, timeout=15.0, service_name=SERVICE_NAME):
    """Poll SCM until the service reaches wanted state. Returns (ok, last_state)."""
    deadline = time.time() + max(0.0, timeout)
    last_state = ""
    while True:
        info = query_service_state(service_name)
        last_state = info["state"]
        if last_state == wanted:
            return True, last_state
        if time.time() >= deadline:
            return False, last_state
        time.sleep(0.15)


def _open_service(access, service_name=SERVICE_NAME):
    scm = advapi32.OpenSCManagerW(None, None, SC_MANAGER_CONNECT)
    if not scm:
        return None, None, win_error_message(ctypes.get_last_error())
    service = advapi32.OpenServiceW(scm, service_name, access)
    if not service:
        error = win_error_message(ctypes.get_last_error())
        advapi32.CloseServiceHandle(scm)
        return None, None, error
    return scm, service, ""


def start_service(service_name=SERVICE_NAME):
    """Ask the Windows service to start. Returns (ok, message)."""
    scm, service, error = _open_service(SERVICE_START | SERVICE_QUERY_STATUS, service_name)
    if not service:
        return False, error
    try:
        if advapi32.StartServiceW(service, 0, None):
            return True, "Starting the portal service..."
        code = ctypes.get_last_error()
        if code == ERROR_SERVICE_ALREADY_RUNNING:
            return True, "The portal service is already running."
        return False, win_error_message(code)
    finally:
        advapi32.CloseServiceHandle(service)
        advapi32.CloseServiceHandle(scm)


def stop_service(service_name=SERVICE_NAME):
    """Ask the Windows service to stop. Returns (ok, message)."""
    scm, service, error = _open_service(SERVICE_STOP | SERVICE_QUERY_STATUS, service_name)
    if not service:
        return False, error
    try:
        deadline = time.time() + 8.0
        while True:
            status = SERVICE_STATUS()
            if advapi32.ControlService(service, SERVICE_CONTROL_STOP, ctypes.byref(status)):
                return True, "Stopping the portal service..."
            code = ctypes.get_last_error()
            if code in (ERROR_SERVICE_NOT_ACTIVE, ERROR_SERVICE_DOES_NOT_EXIST):
                return True, "The portal service is already stopped."
            if code == ERROR_SERVICE_CANNOT_ACCEPT_CTRL and time.time() < deadline:
                # The service may still be starting (or already stopping).
                current = _query_status(service)
                if current is not None and int(current.dwCurrentState) == 1:
                    return True, "The portal service is already stopped."
                time.sleep(0.2)
                continue
            return False, win_error_message(code)
    finally:
        advapi32.CloseServiceHandle(service)
        advapi32.CloseServiceHandle(scm)


def restart_service(timeout=20.0, service_name=SERVICE_NAME):
    """Stop the service (if active), wait, then start it. Returns (ok, message)."""
    info = query_service_state(service_name)
    if not info["exists"]:
        return False, "The background service is not installed."
    if info["state"] != "stopped":
        ok, message = stop_service(service_name)
        if not ok:
            return False, message
        stopped, last_state = wait_for_service_state("stopped", timeout, service_name)
        if not stopped:
            return False, f"The portal service did not stop in time (state: {last_state or 'unknown'})."
    ok, message = start_service(service_name)
    if not ok:
        return False, message
    return True, "Starting the portal service..."


def read_service_state(data_dir):
    """Read data/service_state.json written by the service supervisor."""
    path = Path(data_dir) / "service_state.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _ack_path(data_dir):
    return Path(data_dir) / "tray_events.json"


def read_event_ack(data_dir):
    try:
        data = json.loads(_ack_path(data_dir).read_text(encoding="utf-8"))
        return int(data.get("event_id", 0))
    except (OSError, ValueError, TypeError, AttributeError):
        return 0


def write_event_ack(data_dir, event_id):
    try:
        path = _ack_path(data_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"event_id": int(event_id)}), encoding="utf-8")
    except OSError:
        pass


def run_service_setup(app_home, action="install", timeout=180):
    """Run the elevated setup helper via UAC and wait for it to finish.

    Returns dict with keys: cancelled (bool), code (int), message (str).
    """
    helper = setup_helper_exe(app_home)
    if not helper.is_file():
        return {
            "cancelled": False,
            "code": -1,
            "message": f"The service setup helper was not found: {helper}",
        }
    result_path = Path(tempfile.gettempdir()) / f"portal-service-setup-{os.getpid()}-{int(time.time())}.txt"
    try:
        result_path.unlink()
    except OSError:
        pass
    if action == "install":
        params = f'install "{Path(app_home)}" "{result_path}"'
    else:
        params = f'uninstall "{result_path}"'
    sei = SHELLEXECUTEINFOW()
    sei.cbSize = ctypes.sizeof(SHELLEXECUTEINFOW)
    sei.fMask = 0x00000040  # SEE_MASK_NOCLOSEPROCESS
    sei.hwnd = None
    sei.lpVerb = "runas"
    sei.lpFile = str(helper)
    sei.lpParameters = params
    sei.lpDirectory = str(Path(app_home))
    sei.nShow = 1  # SW_SHOWNORMAL
    ctypes.set_last_error(0)
    ok = shell32.ShellExecuteExW(ctypes.byref(sei))
    if not ok:
        code = ctypes.get_last_error()
        if code == ERROR_CANCELLED:
            return {"cancelled": True, "code": 0, "message": "Administrator permission was cancelled."}
        return {"cancelled": False, "code": -1, "message": win_error_message(code)}
    process = sei.hProcess
    exit_code = -1
    try:
        wait_ms = int(timeout * 1000)
        wait_result = kernel32.WaitForSingleObject(process, wait_ms)
        if wait_result != WAIT_OBJECT_0:
            return {
                "cancelled": False,
                "code": -1,
                "message": "The background service installer did not finish in time.",
            }
        code = wintypes.DWORD(0)
        if kernel32.GetExitCodeProcess(process, ctypes.byref(code)):
            exit_code = int(code.value)
    finally:
        kernel32.CloseHandle(process)
    message = ""
    try:
        message = result_path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        message = ""
    finally:
        try:
            result_path.unlink()
        except OSError:
            pass
    if not message:
        message = "The background service installer finished." if exit_code == 0 else (
            f"The background service installer failed (exit code {exit_code})."
        )
    return {"cancelled": False, "code": exit_code, "message": message}
