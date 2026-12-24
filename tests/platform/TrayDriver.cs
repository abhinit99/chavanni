// Exercise the real WinForms menu without mouse input or a second copy of the user's launcher.
using System;
using System.IO;
using System.Reflection;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

internal static class TrayDriver
{
    private static ApplicationContext context;

    private static ToolStripMenuItem Item(string name)
    {
        return (ToolStripMenuItem)context.GetType()
            .GetField(name, BindingFlags.Instance | BindingFlags.NonPublic).GetValue(context);
    }

    private static async void Exercise(object sender, EventArgs args)
    {
        Application.Idle -= Exercise;
        foreach (string action in actions)
        {
            var item = Item(action == "ready" ? "open" : action);
            while (!item.Enabled) await Task.Delay(50);
            Console.WriteLine(action + ": restart=" + Item("restart").Enabled);
            if (action != "ready") item.PerformClick();
        }
    }

    private static string[] actions;

    [STAThread]
    private static void Main(string[] args)
    {
        actions = args;
        var launcher = Assembly.LoadFrom(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "Chavanni.exe"));
        var type = launcher.GetType("Chavanni.TrayContext", true);
        using (var request = new AutoResetEvent(false))
        using (context = (ApplicationContext)Activator.CreateInstance(type,
            BindingFlags.Instance | BindingFlags.NonPublic, null, new object[] { request, true }, null))
        {
            var icon = (NotifyIcon)type.GetField("tray", BindingFlags.Instance | BindingFlags.NonPublic).GetValue(context);
            icon.Visible = false;
            Application.Idle += Exercise;
            Application.Run(context);
        }
    }
}
