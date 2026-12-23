using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;

internal static class StudentPortalLauncher
{
    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern int MessageBox(IntPtr window, string text, string caption, uint type);

    [STAThread]
    private static int Main()
    {
        string home = AppDomain.CurrentDomain.BaseDirectory;
        string batch = Path.Combine(home, "start_portal_gui.bat");
        if (!File.Exists(batch))
        {
            MessageBox(IntPtr.Zero, "The readable launcher script was not found beside this program:\n\n" + batch,
                "Student Portal", 0x10);
            return 1;
        }

        try
        {
            ProcessStartInfo start = new ProcessStartInfo("cmd.exe", "/d /c call \"" + batch + "\"");
            start.WorkingDirectory = home;
            start.CreateNoWindow = true;
            start.UseShellExecute = false;
            start.WindowStyle = ProcessWindowStyle.Hidden;
            Process.Start(start);
            return 0;
        }
        catch (Exception error)
        {
            MessageBox(IntPtr.Zero, "Could not run the launcher script:\n\n" + error.Message,
                "Student Portal", 0x10);
            return 1;
        }
    }
}
