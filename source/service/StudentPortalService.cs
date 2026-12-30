using System;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Principal;
using System.ServiceProcess;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;

namespace SaaiqSAS.PortalService
{
    public class PortalWindowsService : ServiceBase
    {
        public const string PortalServiceName = "SaaiqSASStudentPortal";
        public const string FirewallRuleName = "SaaiqSAS Student Portal";

        private Supervisor supervisor;
        private Thread worker;

        public PortalWindowsService()
        {
            this.ServiceName = PortalServiceName;
            this.CanStop = true;
            this.CanShutdown = true;
        }

        protected override void OnStart(string[] args)
        {
            string appHome = Supervisor.DefaultAppHome();
            this.supervisor = new Supervisor(appHome, true);
            this.worker = new Thread(new ThreadStart(this.supervisor.Run));
            this.worker.IsBackground = true;
            this.worker.Start();
        }

        protected override void OnStop()
        {
            StopSupervisor();
        }

        protected override void OnShutdown()
        {
            StopSupervisor();
        }

        private void StopSupervisor()
        {
            if (this.supervisor != null)
            {
                this.supervisor.RequestStop();
            }
            if (this.worker != null && this.worker.IsAlive)
            {
                this.worker.Join(12000);
            }
            if (this.supervisor != null)
            {
                this.supervisor.Cleanup();
                this.supervisor.MarkStopped();
            }
        }
    }

    public class Supervisor
    {
        private readonly string appHome;
        private readonly string runtimeDir;
        private readonly string dataDir;
        private readonly string serverExe;
        private readonly string settingsPath;
        private readonly string statePath;
        private readonly string logPath;
        private readonly bool serviceMode;

        private readonly ManualResetEvent stopEvent = new ManualResetEvent(false);
        private readonly object stateLock = new object();
        private readonly object logLock = new object();
        private readonly object childLock = new object();

        private Process child;
        private string currentState = "starting";
        private bool serverRunning;
        private int serverPid;
        private int currentPort = 8765;
        private int restarts;
        private string lastError = "";
        private string lastEvent = "";
        private string lastEventMessage = "";
        private int eventId;
        private int firewallPort;

        [DllImport("advapi32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
        private static extern IntPtr OpenSCManager(string machineName, string databaseName, uint access);
        [DllImport("advapi32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
        private static extern IntPtr OpenService(IntPtr scm, string serviceName, uint access);
        [DllImport("advapi32.dll", SetLastError = true)]
        private static extern bool ControlService(IntPtr service, uint control, out SERVICE_STATUS status);
        [DllImport("advapi32.dll", SetLastError = true)]
        private static extern bool CloseServiceHandle(IntPtr handle);

        [StructLayout(LayoutKind.Sequential)]
        private struct SERVICE_STATUS
        {
            public uint dwServiceType;
            public uint dwCurrentState;
            public uint dwControlsAccepted;
            public uint dwWin32ExitCode;
            public uint dwServiceSpecificExitCode;
            public uint dwCheckPoint;
            public uint dwWaitHint;
        }

        public Supervisor(string appHome, bool serviceMode)
        {
            this.appHome = Path.GetFullPath(appHome);
            this.runtimeDir = Path.Combine(this.appHome, "runtime");
            this.dataDir = Path.Combine(this.appHome, "data");
            this.serverExe = Path.Combine(this.runtimeDir, "packages", "StudentPortalServer", "StudentPortalServer.exe");
            this.settingsPath = Path.Combine(this.dataDir, "portal_settings.json");
            this.statePath = Path.Combine(this.dataDir, "service_state.json");
            this.logPath = Path.Combine(this.dataDir, "server.log");
            this.serviceMode = serviceMode;
            try
            {
                Directory.CreateDirectory(this.dataDir);
            }
            catch
            {
            }
            this.eventId = ReadPreviousEventId();
        }

        public static string DefaultAppHome()
        {
            string exe = Process.GetCurrentProcess().MainModule.FileName;
            string runtime = Path.GetDirectoryName(exe);
            if (string.Equals(Path.GetFileName(runtime), "runtime", StringComparison.OrdinalIgnoreCase))
            {
                return Path.GetDirectoryName(runtime);
            }
            return runtime;
        }

        private int ReadPreviousEventId()
        {
            try
            {
                if (!File.Exists(this.statePath)) return 0;
                string text = File.ReadAllText(this.statePath);
                Match match = Regex.Match(text, "\"event_id\"\\s*:\\s*(\\d+)");
                int value;
                if (match.Success && int.TryParse(match.Groups[1].Value, out value)) return value;
            }
            catch
            {
            }
            return 0;
        }

        private int ReadPort()
        {
            try
            {
                if (File.Exists(this.settingsPath))
                {
                    string text = File.ReadAllText(this.settingsPath);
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

        private void EnsureFirewallRule(int port)
        {
            if (!this.serviceMode && !IsAdministrator())
            {
                this.Log("Skipping Windows Firewall rule because the supervisor is not running as the service or as an administrator.");
                return;
            }
            if (this.firewallPort == port) return;
            int ignored;
            RunNetsh("advfirewall firewall delete rule name=\"" + PortalWindowsService.FirewallRuleName + "\"", out ignored);
            int addCode;
            string addOutput = RunNetsh(
                "advfirewall firewall add rule name=\"" + PortalWindowsService.FirewallRuleName +
                "\" dir=in action=allow protocol=TCP localport=" + port.ToString(CultureInfo.InvariantCulture) +
                " profile=any enable=yes",
                out addCode);
            string portText = port.ToString(CultureInfo.InvariantCulture);
            if (addCode == 0)
            {
                this.firewallPort = port;
                this.Log("Windows Firewall allows inbound TCP port " + portText + " for the portal (" +
                         PortalWindowsService.FirewallRuleName + ").");
            }
            else
            {
                this.Log("Could not open Windows Firewall TCP port " + portText + " (" + addOutput + ").");
            }
        }

        private void Log(string message)
        {
            try
            {
                lock (this.logLock)
                {
                    string line = string.Format("{0} [service] {1}", DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss", CultureInfo.InvariantCulture), message);
                    using (FileStream stream = new FileStream(this.logPath, FileMode.Append, FileAccess.Write, FileShare.ReadWrite))
                    using (StreamWriter writer = new StreamWriter(stream, new UTF8Encoding(false)))
                    {
                        writer.WriteLine(line);
                        writer.Flush();
                    }
                }
            }
            catch
            {
            }
        }

        private static string JsonEscape(string value)
        {
            if (value == null) return "";
            StringBuilder builder = new StringBuilder();
            foreach (char ch in value)
            {
                switch (ch)
                {
                    case '\\': builder.Append("\\\\"); break;
                    case '"': builder.Append("\\\""); break;
                    case '\r': builder.Append("\\r"); break;
                    case '\n': builder.Append("\\n"); break;
                    case '\t': builder.Append("\\t"); break;
                    default:
                        if (ch < ' ') builder.Append(" ");
                        else builder.Append(ch);
                        break;
                }
            }
            return builder.ToString();
        }

        private void WriteStateLocked()
        {
            try
            {
                Directory.CreateDirectory(this.dataDir);
                StringBuilder json = new StringBuilder();
                json.Append("{\n");
                json.Append("  \"state\": \"").Append(JsonEscape(this.currentState)).Append("\",\n");
                json.Append("  \"server_running\": ").Append(this.serverRunning ? "true" : "false").Append(",\n");
                json.Append("  \"pid\": ").Append(this.serverPid.ToString(CultureInfo.InvariantCulture)).Append(",\n");
                json.Append("  \"port\": ").Append(this.currentPort.ToString(CultureInfo.InvariantCulture)).Append(",\n");
                json.Append("  \"restarts\": ").Append(this.restarts.ToString(CultureInfo.InvariantCulture)).Append(",\n");
                json.Append("  \"last_error\": \"").Append(JsonEscape(this.lastError)).Append("\",\n");
                json.Append("  \"last_event\": \"").Append(JsonEscape(this.lastEvent)).Append("\",\n");
                json.Append("  \"last_event_message\": \"").Append(JsonEscape(this.lastEventMessage)).Append("\",\n");
                json.Append("  \"event_id\": ").Append(this.eventId.ToString(CultureInfo.InvariantCulture)).Append(",\n");
                json.Append("  \"updated_at\": \"").Append(DateTime.UtcNow.ToString("o", CultureInfo.InvariantCulture)).Append("\"\n");
                json.Append("}\n");
                string temp = this.statePath + ".tmp";
                File.WriteAllText(temp, json.ToString(), new UTF8Encoding(false));
                for (int attempt = 0; attempt < 5; attempt++)
                {
                    try
                    {
                        if (File.Exists(this.statePath))
                        {
                            File.Replace(temp, this.statePath, null);
                        }
                        else
                        {
                            File.Move(temp, this.statePath);
                        }
                        return;
                    }
                    catch (IOException)
                    {
                        Thread.Sleep(40);
                    }
                }
                File.Copy(temp, this.statePath, true);
                try { File.Delete(temp); } catch { }
            }
            catch
            {
            }
        }

        private void Publish(string state, bool running, int pid, string error)
        {
            lock (this.stateLock)
            {
                this.currentState = state;
                this.serverRunning = running;
                this.serverPid = pid;
                this.lastError = error ?? "";
                this.currentPort = this.ReadPort();
                this.WriteStateLocked();
            }
        }

        private void RaiseEvent(string kind, string message)
        {
            lock (this.stateLock)
            {
                this.eventId = this.eventId + 1;
                this.lastEvent = kind;
                this.lastEventMessage = message ?? "";
                this.WriteStateLocked();
            }
        }

        public void RequestStop()
        {
            this.stopEvent.Set();
        }

        public void MarkStopped()
        {
            lock (this.stateLock)
            {
                if (this.currentState == "failed")
                {
                    return;
                }
            }
            this.Publish("stopped", false, 0, "");
            this.Log("Service stopped.");
        }

        public void Cleanup()
        {
            this.StopChild();
        }

        private Process TryStartServer(out string failure)
        {
            failure = "";
            try
            {
                if (!File.Exists(this.serverExe))
                {
                    failure = "Server executable not found: " + this.serverExe;
                    this.Log(failure);
                    return null;
                }
                int port = this.ReadPort();
                this.EnsureFirewallRule(port);
                ProcessStartInfo info = new ProcessStartInfo();
                info.FileName = this.serverExe;
                info.WorkingDirectory = this.appHome;
                info.UseShellExecute = false;
                info.CreateNoWindow = true;
                info.RedirectStandardOutput = true;
                info.RedirectStandardError = true;
                info.EnvironmentVariables["PORTAL_DATA_DIR"] = this.dataDir;
                info.EnvironmentVariables["PORTAL_PORT"] = port.ToString(CultureInfo.InvariantCulture);
                info.EnvironmentVariables["PORTAL_HOST"] = "0.0.0.0";
                info.EnvironmentVariables.Remove("PORTAL_STATIC_DIR");

                Process process = new Process();
                process.StartInfo = info;
                process.OutputDataReceived += delegate(object sender, DataReceivedEventArgs args)
                {
                    if (args.Data != null) this.Log("[server] " + args.Data);
                };
                process.ErrorDataReceived += delegate(object sender, DataReceivedEventArgs args)
                {
                    if (args.Data != null) this.Log("[server] " + args.Data);
                };
                process.Start();
                process.BeginOutputReadLine();
                process.BeginErrorReadLine();
                this.Log("Portal server started (pid " + process.Id.ToString(CultureInfo.InvariantCulture) + ", port " + port.ToString(CultureInfo.InvariantCulture) + ", all network interfaces).");
                return process;
            }
            catch (Exception error)
            {
                failure = "Could not start the portal server: " + error.Message;
                this.Log(failure);
                return null;
            }
        }

        private void KillOrphanServer()
        {
            try
            {
                if (!File.Exists(this.statePath)) return;
                string text = File.ReadAllText(this.statePath);
                Match match = Regex.Match(text, "\"pid\"\\s*:\\s*(\\d+)");
                int pid;
                if (!match.Success || !int.TryParse(match.Groups[1].Value, out pid) || pid <= 0) return;
                Process orphan;
                try
                {
                    orphan = Process.GetProcessById(pid);
                }
                catch (ArgumentException)
                {
                    return;
                }
                try
                {
                    if (orphan.HasExited) return;
                    string path = orphan.MainModule.FileName;
                    if (!string.Equals(Path.GetFullPath(path), Path.GetFullPath(this.serverExe), StringComparison.OrdinalIgnoreCase))
                    {
                        return;
                    }
                    this.Log("Stopping leftover portal server process (pid " + pid.ToString(CultureInfo.InvariantCulture) + ").");
                    orphan.Kill();
                    orphan.WaitForExit(6000);
                }
                catch
                {
                }
                finally
                {
                    orphan.Dispose();
                }
            }
            catch
            {
            }
        }

        private void StopChild()
        {
            lock (this.childLock)
            {
                Process process = this.child;
                this.child = null;
                if (process == null) return;
                try
                {
                    if (!process.HasExited)
                    {
                        process.Kill();
                        process.WaitForExit(6000);
                    }
                }
                catch
                {
                }
                try { process.Dispose(); } catch { }
            }
        }

        private void StopSelf()
        {
            IntPtr scm = IntPtr.Zero;
            IntPtr service = IntPtr.Zero;
            try
            {
                scm = OpenSCManager(null, null, 0x0001); // SC_MANAGER_CONNECT
                if (scm == IntPtr.Zero) return;
                service = OpenService(scm, PortalWindowsService.PortalServiceName, 0x0020); // SERVICE_STOP
                if (service == IntPtr.Zero) return;
                SERVICE_STATUS status;
                ControlService(service, 1, out status); // SERVICE_CONTROL_STOP
            }
            catch
            {
            }
            finally
            {
                if (service != IntPtr.Zero) CloseServiceHandle(service);
                if (scm != IntPtr.Zero) CloseServiceHandle(scm);
            }
        }

        private void Fail(string errorMessage, string eventMessage)
        {
            this.RaiseEvent("failed", eventMessage);
            this.Publish("failed", false, 0, errorMessage);
            this.Log("Giving up until manually started: " + errorMessage);
            if (this.serviceMode)
            {
                this.StopSelf();
            }
        }

        public void Run()
        {
            bool retryUsed = false;
            this.eventId = ReadPreviousEventId();
            this.lastEvent = "";
            this.lastEventMessage = "";
            this.KillOrphanServer();
            this.Publish("starting", false, 0, "");
            this.Log("Service supervisor starting in " + this.appHome);

            while (!this.stopEvent.WaitOne(0))
            {
                string launchError;
                Process process = this.TryStartServer(out launchError);
                if (process == null)
                {
                    this.lastError = launchError;
                    if (!retryUsed)
                    {
                        retryUsed = true;
                        this.restarts = this.restarts + 1;
                        this.RaiseEvent("restarting", "The portal server could not start and is retrying automatically.");
                        this.Publish("restarting", false, 0, launchError);
                        if (this.stopEvent.WaitOne(2500)) break;
                        continue;
                    }
                    this.Fail(launchError, "The portal server could not be started after an automatic retry.");
                    return;
                }

                lock (this.childLock)
                {
                    this.child = process;
                }
                this.Publish("running", true, process.Id, "");

                bool exited = false;
                while (!this.stopEvent.WaitOne(250))
                {
                    try
                    {
                        if (process.HasExited)
                        {
                            exited = true;
                            break;
                        }
                    }
                    catch
                    {
                        exited = true;
                        break;
                    }
                }

                if (!exited)
                {
                    if (this.stopEvent.WaitOne(0))
                    {
                        this.StopChild();
                        this.Publish("stopped", false, 0, "");
                        this.Log("Service stopping; portal server stopped.");
                        return;
                    }
                    exited = true;
                }

                // Make sure the process handle is cleared before deciding to restart.
                lock (this.childLock)
                {
                    if (object.ReferenceEquals(this.child, process))
                    {
                        this.child = null;
                    }
                }

                int exitCode = 0;
                try
                {
                    if (process.HasExited)
                    {
                        exitCode = process.ExitCode;
                    }
                }
                catch
                {
                }
                try { process.Dispose(); } catch { }

                if (this.stopEvent.WaitOne(0))
                {
                    this.Publish("stopped", false, 0, "");
                    return;
                }

                string crashMessage = "Portal server exited unexpectedly (exit code " + exitCode.ToString(CultureInfo.InvariantCulture) + ").";
                this.Log(crashMessage);

                if (!retryUsed)
                {
                    retryUsed = true;
                    this.restarts = this.restarts + 1;
                    this.RaiseEvent("restarting", "The portal server stopped unexpectedly and restarted automatically once.");
                    this.Publish("restarting", false, 0, crashMessage);
                    if (this.stopEvent.WaitOne(2000))
                    {
                        this.Publish("stopped", false, 0, "");
                        return;
                    }
                    continue;
                }

                this.Fail(crashMessage, "The portal server stopped again after an automatic restart. Start it again from the tray icon and check the server log.");
                return;
            }

            this.StopChild();
            this.Publish("stopped", false, 0, "");
        }
    }

    internal static class Program
    {
        private static int Main(string[] args)
        {
            if (args.Length >= 1 && string.Equals(args[0], "--console", StringComparison.OrdinalIgnoreCase))
            {
                string appHome = args.Length >= 2 ? args[1] : Supervisor.DefaultAppHome();
                Supervisor supervisor = new Supervisor(appHome, false);
                Console.CancelKeyPress += delegate(object sender, ConsoleCancelEventArgs e)
                {
                    e.Cancel = true;
                    supervisor.RequestStop();
                };
                Thread worker = new Thread(new ThreadStart(supervisor.Run));
                worker.IsBackground = true;
                worker.Start();
                worker.Join();
                supervisor.RequestStop();
                supervisor.Cleanup();
                supervisor.MarkStopped();
                return 0;
            }
            ServiceBase.Run(new PortalWindowsService());
            return 0;
        }
    }
}
