using System;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Principal;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using Microsoft.Win32;

internal static class StudentPortalServiceSetup
{
    private const string ServiceName = "SaaiqSASStudentPortal";
    private const string DisplayName = "SaaiqSAS Student Portal";
    private const string Description =
        "Runs the saaiqSAS Student Portal server in the background when Windows starts, " +
        "before any user signs in. Managed from the Student Portal tray icon.";
    private const string RunKeyPath = @"Software\Microsoft\Windows\CurrentVersion\Run";
    private const string RunValueName = "SaaiqSASStudentPortalTray";
    private const string FirewallRuleName = "SaaiqSAS Student Portal";

    private const uint SC_MANAGER_ALL_ACCESS = 0xF003F;
    private const uint SERVICE_ALL_ACCESS = 0xF01FF;
    private const uint SERVICE_WIN32_OWN_PROCESS = 0x00000010;
    private const uint SERVICE_AUTO_START = 0x00000002;
    private const uint SERVICE_ERROR_NORMAL = 0x00000001;
    private const uint SERVICE_CONTROL_STOP = 0x00000001;
    private const uint SERVICE_STOPPED = 0x00000001;
    private const uint SERVICE_START_PENDING = 0x00000002;
    private const uint SERVICE_STOP_PENDING = 0x00000003;
    private const uint SERVICE_RUNNING = 0x00000004;
    private const uint SERVICE_QUERY_STATUS = 0x00000004;
    private const int ERROR_SERVICE_DOES_NOT_EXIST = 1060;
    private const int ERROR_SERVICE_ALREADY_RUNNING = 1056;
    private const int ERROR_SERVICE_NOT_ACTIVE = 1062;
    private const int ERROR_SERVICE_MARKED_FOR_DELETE = 1072;
    private const int ERROR_SERVICE_EXISTS = 1073;
    private const uint DACL_SECURITY_INFORMATION = 0x00000004;
    private const uint SDDL_REVISION_1 = 1;

    // SYSTEM: full; Administrators: full; Interactive users: start/stop/query
    // and control; Service logon users: query; Everyone: read-only SDDL.
    private const string ServiceSddl =
        "D:(A;;CCLCSWRPWPDTLOCRRC;;;SY)" +
        "(A;;CCDCLCSWRPWPDTLOCRSDRCWDWO;;;BA)" +
        "(A;;CCLCSWRPWPDTLOCRRC;;;IU)" +
        "(A;;CCLCSWLOCRRC;;;SU)" +
        "S:(AU;FA;CCDCLCSWRPWPDTLOCRSDRCWDWO;;;WD)";

    [StructLayout(LayoutKind.Sequential)]
    private struct SERVICE_STATUS_PROCESS
    {
        public uint dwServiceType;
        public uint dwCurrentState;
        public uint dwControlsAccepted;
        public uint dwWin32ExitCode;
        public uint dwServiceSpecificExitCode;
        public uint dwCheckPoint;
        public uint dwWaitHint;
        public uint dwProcessId;
        public uint dwServiceFlags;
    }

    [DllImport("advapi32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern IntPtr OpenSCManager(string machineName, string databaseName, uint access);

    [DllImport("advapi32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern IntPtr OpenService(IntPtr scm, string serviceName, uint access);

    [DllImport("advapi32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern IntPtr CreateService(
        IntPtr scm, string serviceName, string displayName, uint desiredAccess,
        uint serviceType, uint startType, uint errorControl, string binaryPathName,
        string loadOrderGroup, IntPtr tagId, string dependencies,
        string serviceStartName, string password);

    [DllImport("advapi32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern bool ChangeServiceConfig(
        IntPtr service, uint serviceType, uint startType, uint errorControl,
        string binaryPathName, string loadOrderGroup, IntPtr tagId, string dependencies,
        string serviceStartName, string password, string displayName);

    [DllImport("advapi32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern bool ChangeServiceConfig2(IntPtr service, uint infoLevel, ref SERVICE_DESCRIPTION info);

    [StructLayout(LayoutKind.Sequential)]
    private struct SERVICE_DESCRIPTION
    {
        public IntPtr lpDescription;
    }

    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern bool QueryServiceStatusEx(
        IntPtr service, int infoLevel, out SERVICE_STATUS_PROCESS status, uint bufferSize, out uint needed);

    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern bool ControlService(IntPtr service, uint control, out SERVICE_STATUS_PROCESS status);

    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern bool StartService(IntPtr service, uint argCount, IntPtr arguments);

    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern bool DeleteService(IntPtr service);

    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern bool CloseServiceHandle(IntPtr handle);

    [DllImport("advapi32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern bool ConvertStringSecurityDescriptorToSecurityDescriptor(
        string stringSecurityDescriptor, uint revision, out IntPtr securityDescriptor, out uint size);

    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern bool SetServiceObjectSecurity(IntPtr service, uint securityInformation, IntPtr descriptor);

    [DllImport("kernel32.dll")]
    private static extern IntPtr LocalFree(IntPtr memory);

    private static string WinError()
    {
        int code = Marshal.GetLastWin32Error();
        try
        {
            return new System.ComponentModel.Win32Exception(code).Message + " (" + code + ")";
        }
        catch
        {
            return "Windows error " + code;
        }
    }

    private static string RunNetsh(string arguments, out int exitCode)
    {
        exitCode = -1;
        try
        {
            string netsh = Path.Combine(Environment.SystemDirectory, "netsh.exe");
            if (!File.Exists(netsh)) netsh = "netsh.exe";
            ProcessStartInfo info = new ProcessStartInfo();
            info.FileName = netsh;
            info.Arguments = arguments;
            info.UseShellExecute = false;
            info.CreateNoWindow = true;
            info.RedirectStandardOutput = true;
            info.RedirectStandardError = true;
            using (Process process = new Process())
            {
                process.StartInfo = info;
                process.Start();
                string output = process.StandardOutput.ReadToEnd();
                string error = process.StandardError.ReadToEnd();
                if (!process.WaitForExit(15000))
                {
                    try { process.Kill(); } catch { }
                    return "netsh timed out.";
                }
                exitCode = process.ExitCode;
                return (output + " " + error).Trim();
            }
        }
        catch (Exception error)
        {
            return error.Message;
        }
    }

    private static int ReadPortalPort(string appHome)
    {
        try
        {
            string settingsFile = Path.Combine(appHome, "data", "portal_settings.json");
            if (File.Exists(settingsFile))
            {
                string text = File.ReadAllText(settingsFile);
                Match match = Regex.Match(text, "\"port\"\\s*:\\s*(\\d+)");
                int port;
                if (match.Success && int.TryParse(match.Groups[1].Value, out port) && port >= 1 && port <= 65535)
                {
                    return port;
                }
            }
        }
        catch
        {
        }
        return 8765;
    }

    private static bool ApplyFirewallRule(int port, out string error)
    {
        error = "";
        int ignored;
        RunNetsh("advfirewall firewall delete rule name=\"" + FirewallRuleName + "\"", out ignored);
        int addCode;
        string output = RunNetsh(
            "advfirewall firewall add rule name=\"" + FirewallRuleName +
            "\" dir=in action=allow protocol=TCP localport=" + port.ToString(CultureInfo.InvariantCulture) +
            " profile=any enable=yes",
            out addCode);
        if (addCode == 0) return true;
        error = string.IsNullOrEmpty(output) ? "netsh exited with code " + addCode.ToString(CultureInfo.InvariantCulture) : output;
        return false;
    }

    private static void RemoveFirewallRule()
    {
        int ignored;
        RunNetsh("advfirewall firewall delete rule name=\"" + FirewallRuleName + "\"", out ignored);
    }

    private static int Finish(string resultPath, int code, string message)
    {
        try
        {
            if (!string.IsNullOrEmpty(resultPath))
            {
                File.WriteAllText(resultPath, message, new UTF8Encoding(false));
            }
        }
        catch
        {
        }
        return code;
    }

    private static bool IsAdministrator()
    {
        try
        {
            WindowsIdentity identity = WindowsIdentity.GetCurrent();
            WindowsPrincipal principal = new WindowsPrincipal(identity);
            return principal.IsInRole(WindowsBuiltInRole.Administrator);
        }
        catch
        {
            return false;
        }
    }

    private static bool QueryStatus(IntPtr service, out SERVICE_STATUS_PROCESS status)
    {
        uint needed;
        return QueryServiceStatusEx(service, 0, out status, (uint)Marshal.SizeOf(typeof(SERVICE_STATUS_PROCESS)), out needed);
    }

    private static bool WaitForState(IntPtr service, uint wantedState, int timeoutMs)
    {
        int waited = 0;
        while (waited <= timeoutMs)
        {
            SERVICE_STATUS_PROCESS status;
            if (QueryStatus(service, out status))
            {
                if (status.dwCurrentState == wantedState) return true;
                if (status.dwCurrentState == SERVICE_STOPPED && wantedState != SERVICE_STOPPED) return false;
            }
            Thread.Sleep(250);
            waited += 250;
        }
        return false;
    }

    private static bool StopServiceAndWait(IntPtr service, out string error)
    {
        error = "";
        SERVICE_STATUS_PROCESS status;
        if (!QueryStatus(service, out status))
        {
            error = "Could not query the existing service: " + WinError();
            return false;
        }
        if (status.dwCurrentState == SERVICE_STOPPED) return true;
        SERVICE_STATUS_PROCESS ignored;
        if (!ControlService(service, SERVICE_CONTROL_STOP, out ignored))
        {
            int code = Marshal.GetLastWin32Error();
            if (code != ERROR_SERVICE_NOT_ACTIVE && code != ERROR_SERVICE_DOES_NOT_EXIST)
            {
                error = "Could not stop the existing portal service: " + WinError();
                return false;
            }
        }
        if (!WaitForState(service, SERVICE_STOPPED, 15000))
        {
            error = "The existing portal service did not stop in time. Try again once it has stopped.";
            return false;
        }
        return true;
    }

    private static void SetDescription(IntPtr service)
    {
        IntPtr text = Marshal.StringToHGlobalUni(Description);
        try
        {
            SERVICE_DESCRIPTION info = new SERVICE_DESCRIPTION();
            info.lpDescription = text;
            ChangeServiceConfig2(service, 1, ref info);
        }
        finally
        {
            Marshal.FreeHGlobal(text);
        }
    }

    private static bool ApplyPermissions(IntPtr service, out string error)
    {
        error = "";
        IntPtr descriptor;
        uint size;
        if (!ConvertStringSecurityDescriptorToSecurityDescriptor(ServiceSddl, SDDL_REVISION_1, out descriptor, out size))
        {
            error = "Could not build the service permissions descriptor: " + WinError();
            return false;
        }
        try
        {
            if (!SetServiceObjectSecurity(service, DACL_SECURITY_INFORMATION, descriptor))
            {
                error = "Could not grant tray start/stop permissions on the service: " + WinError();
                return false;
            }
        }
        finally
        {
            LocalFree(descriptor);
        }
        return true;
    }

    private static int Install(string appHome, string resultPath)
    {
        string runtimeDir = Path.Combine(appHome, "runtime");
        string serviceExe = Path.Combine(runtimeDir, "StudentPortalService.exe");
        string serverExe = Path.Combine(runtimeDir, "packages", "StudentPortalServer", "StudentPortalServer.exe");
        string trayExe = Path.Combine(runtimeDir, "StudentPortalControlPanel.exe");
        if (!File.Exists(serviceExe)) return Finish(resultPath, 1, "Background service executable not found: " + serviceExe);
        if (!File.Exists(serverExe)) return Finish(resultPath, 1, "Portal server executable not found: " + serverExe);
        if (!File.Exists(trayExe)) return Finish(resultPath, 1, "Control Panel executable not found: " + trayExe);

        string quotedExe = "\"" + serviceExe + "\"";
        IntPtr scm = OpenSCManager(null, null, SC_MANAGER_ALL_ACCESS);
        if (scm == IntPtr.Zero)
        {
            return Finish(resultPath, 1, "Could not open the Windows Service Control Manager: " + WinError());
        }
        IntPtr service = IntPtr.Zero;
        bool created = false;
        bool existing = false;
        try
        {
            service = OpenService(scm, ServiceName, SERVICE_ALL_ACCESS);
            if (service == IntPtr.Zero)
            {
                int code = Marshal.GetLastWin32Error();
                if (code != ERROR_SERVICE_DOES_NOT_EXIST)
                {
                    return Finish(resultPath, 1, "Could not open the existing portal service: " + WinError());
                }
                service = CreateService(
                    scm, ServiceName, DisplayName, SERVICE_ALL_ACCESS,
                    SERVICE_WIN32_OWN_PROCESS, SERVICE_AUTO_START, SERVICE_ERROR_NORMAL,
                    quotedExe, null, IntPtr.Zero, null, null, null);
                if (service == IntPtr.Zero)
                {
                    code = Marshal.GetLastWin32Error();
                    if (code != ERROR_SERVICE_EXISTS)
                    {
                        return Finish(resultPath, 1, "Could not create the background service: " + WinError());
                    }
                    // Another copy of the setup helper created the single service
                    // at the same moment. Reopen that same service and override it.
                    service = OpenService(scm, ServiceName, SERVICE_ALL_ACCESS);
                    if (service == IntPtr.Zero)
                    {
                        return Finish(resultPath, 1, "Could not open the existing portal service: " + WinError());
                    }
                    existing = true;
                }
                else
                {
                    created = true;
                }
            }
            else
            {
                existing = true;
            }
            if (existing)
            {
                string stopError;
                if (!StopServiceAndWait(service, out stopError))
                {
                    return Finish(resultPath, 1, stopError);
                }
                if (!ChangeServiceConfig(
                    service, SERVICE_WIN32_OWN_PROCESS, SERVICE_AUTO_START, SERVICE_ERROR_NORMAL,
                    quotedExe, null, IntPtr.Zero, null, null, null, DisplayName))
                {
                    return Finish(resultPath, 1, "Could not update the background service configuration: " + WinError());
                }
            }

            SetDescription(service);
            string permissionError;
            if (!ApplyPermissions(service, out permissionError))
            {
                return Finish(resultPath, 1, permissionError);
            }

            int port = ReadPortalPort(appHome);
            string firewallError;
            bool firewallOk = ApplyFirewallRule(port, out firewallError);
            string portText = port.ToString(CultureInfo.InvariantCulture);
            string firewallLine = firewallOk
                ? "Windows Firewall allows incoming TCP port " + portText +
                  " so this PC and other devices on your local network can open the portal.\n\n"
                : "Note: the Windows Firewall rule for TCP port " + portText + " could not be added (" +
                  firewallError + "). Allow that port in Windows Firewall if other devices need to connect.\n\n";

            SERVICE_STATUS_PROCESS status;
            if (!QueryStatus(service, out status))
            {
                return Finish(resultPath, 1, "Could not query the service state: " + WinError());
            }
            if (status.dwCurrentState == SERVICE_STOPPED)
            {
                if (!StartService(service, 0, IntPtr.Zero))
                {
                    int code = Marshal.GetLastWin32Error();
                    if (code != ERROR_SERVICE_ALREADY_RUNNING)
                    {
                        return Finish(resultPath, 1, "The background service was installed but could not be started: " + WinError());
                    }
                }
            }
            bool running = WaitForState(service, SERVICE_RUNNING, 5000);

            using (RegistryKey runKey = Registry.LocalMachine.OpenSubKey(RunKeyPath, true))
            {
                if (runKey == null)
                {
                    return Finish(resultPath, 1, "The background service was installed, but the Windows startup entry could not be updated.");
                }
                string trayCommand = "\"" + trayExe + "\" --background";
                runKey.SetValue(RunValueName, trayCommand, RegistryValueKind.String);
            }

            if (running)
            {
                string action = created ? "installed" : "repaired";
                return Finish(resultPath, 0,
                    "Background service " + action + " and running.\n\n" +
                    "The portal server now starts automatically when Windows boots, even before anyone signs in. " +
                    "A system tray icon will appear when any user signs in.\n\n" +
                    firewallLine +
                    "Do not move or rename this Student Portal folder. If you move it, open the Control Panel " +
                    "from the new location and choose Repair background service.");
            }
            return Finish(resultPath, 0,
                "Background service " + (created ? "installed" : "repaired") + ", but it is not running yet.\n\n" +
                firewallLine +
                "Check data\\server.log from the Control Panel or try Start portal.");
        }
        finally
        {
            if (service != IntPtr.Zero) CloseServiceHandle(service);
            if (scm != IntPtr.Zero) CloseServiceHandle(scm);
        }
    }

    private static int Uninstall(string resultPath)
    {
        IntPtr scm = OpenSCManager(null, null, SC_MANAGER_ALL_ACCESS);
        if (scm == IntPtr.Zero)
        {
            return Finish(resultPath, 1, "Could not open the Windows Service Control Manager: " + WinError());
        }
        try
        {
            IntPtr service = OpenService(scm, ServiceName, SERVICE_ALL_ACCESS);
            if (service != IntPtr.Zero)
            {
                try
                {
                    string stopError;
                    if (!StopServiceAndWait(service, out stopError))
                    {
                        return Finish(resultPath, 1, stopError);
                    }
                    if (!DeleteService(service))
                    {
                        int code = Marshal.GetLastWin32Error();
                        if (code != ERROR_SERVICE_MARKED_FOR_DELETE)
                        {
                            return Finish(resultPath, 1, "Could not remove the background service: " + WinError());
                        }
                    }
                }
                finally
                {
                    CloseServiceHandle(service);
                }
            }
            else
            {
                int code = Marshal.GetLastWin32Error();
                if (code != ERROR_SERVICE_DOES_NOT_EXIST)
                {
                    return Finish(resultPath, 1, "Could not open the background service: " + WinError());
                }
            }
        }
        finally
        {
            CloseServiceHandle(scm);
        }
        RemoveFirewallRule();
        try
        {
            using (RegistryKey runKey = Registry.LocalMachine.OpenSubKey(RunKeyPath, true))
            {
                if (runKey != null)
                {
                    runKey.DeleteValue(RunValueName, false);
                }
            }
        }
        catch (Exception error)
        {
            return Finish(resultPath, 1, "The service was removed, but the startup entry could not be cleaned up: " + error.Message);
        }
        return Finish(resultPath, 0, "The background service, firewall rule, and startup tray entry were removed. Portal data was not deleted.");
    }

    private static int Main(string[] args)
    {
        string action = args.Length >= 1 ? args[0].ToLowerInvariant() : "";
        if (action == "install" && args.Length >= 3)
        {
            string resultPath = args[2];
            if (!IsAdministrator())
            {
                return Finish(resultPath, 5, "Administrator permission is required to install the background service.");
            }
            try
            {
                return Install(args[1], resultPath);
            }
            catch (Exception error)
            {
                return Finish(resultPath, 1, "Installing the background service failed: " + error.Message);
            }
        }
        if (action == "uninstall" && args.Length >= 2)
        {
            string resultPath = args[1];
            if (!IsAdministrator())
            {
                return Finish(resultPath, 5, "Administrator permission is required to remove the background service.");
            }
            try
            {
                return Uninstall(resultPath);
            }
            catch (Exception error)
            {
                return Finish(resultPath, 1, "Removing the background service failed: " + error.Message);
            }
        }
        Console.WriteLine("Usage:");
        Console.WriteLine("  StudentPortalServiceSetup.exe install <app-home> <result-file>");
        Console.WriteLine("  StudentPortalServiceSetup.exe uninstall <result-file>");
        return 2;
    }
}
