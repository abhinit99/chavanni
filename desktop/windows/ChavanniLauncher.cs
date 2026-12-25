using System;
using System.ComponentModel;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Runtime.Serialization;
using System.Security;
using System.Security.Principal;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Win32;
using Timer = System.Windows.Forms.Timer;

namespace Chavanni
{
    internal static class Program
    {
        [STAThread]
        private static void Main(string[] args)
        {
            bool quiet = Array.IndexOf(args, "--no-browser") >= 0;
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            string name = @"Local\Chavanni.Desktop." + WindowsIdentity.GetCurrent().User.Value;
            using (var reopen = new EventWaitHandle(false, EventResetMode.AutoReset, name + ".Open"))
            using (var instance = new Mutex(true, name, out bool first))
            {
                if (!first)
                {
                    if (!quiet) reopen.Set();
                    return;
                }
                using (var context = new TrayContext(reopen, quiet))
                    Application.Run(context);
                instance.ReleaseMutex();
            }
        }
    }

    internal sealed class TrayContext : ApplicationContext
    {
        private enum State { Starting, Owned, External, Stopping, Stopped }
        private const string RunKey = @"Software\Microsoft\Windows\CurrentVersion\Run";
        private const string LoginName = "Chavanni";
        private const string ReleasePrefix = "https://github.com/shantanugoel/chavanni/releases/tag/v";
        private readonly NotifyIcon tray;
        private readonly ContextMenuStrip menu = new ContextMenuStrip();
        private readonly ToolStripMenuItem status = new ToolStripMenuItem { Enabled = false };
        private readonly ToolStripMenuItem open = new ToolStripMenuItem("Open Chavanni");
        private readonly ToolStripMenuItem restart = new ToolStripMenuItem();
        private readonly ToolStripMenuItem backup = new ToolStripMenuItem("Back up now");
        private readonly ToolStripMenuItem login = new ToolStripMenuItem("Start at login");
        private readonly ToolStripMenuItem updates = new ToolStripMenuItem("Check for updates");
        private readonly ToolStripMenuItem download = new ToolStripMenuItem { Visible = false };
        private readonly ToolStripMenuItem data = new ToolStripMenuItem("Open data folder");
        private readonly ToolStripMenuItem logs = new ToolStripMenuItem("Open logs folder");
        private readonly ToolStripMenuItem quit = new ToolStripMenuItem();
        private readonly EventWaitHandle reopenRequest;
        private RegisteredWaitHandle requests;
        private readonly Timer daily = new Timer { Interval = 24 * 60 * 60 * 1000 };
        private readonly bool quietLogin;
        private State state;
        private Reply paths;
        private PythonProcess server;
        private Task lifetime = Task.CompletedTask;
        private bool opening, backingUp, openWhenReady;
        private string releaseUrl;

        internal TrayContext(EventWaitHandle reopen, bool quiet)
        {
            quietLogin = quiet;
            reopenRequest = reopen;
            menu.Items.AddRange(new ToolStripItem[] {
                status, new ToolStripSeparator(), open, restart, backup, new ToolStripSeparator(),
                login, download, updates, data, logs, new ToolStripSeparator(), quit
            });
            tray = new NotifyIcon {
                Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath),
                ContextMenuStrip = menu, Visible = true
            };
            open.Click += async (s, e) => await OpenAsync();
            tray.DoubleClick += async (s, e) => await OpenAsync();
            restart.Click += async (s, e) => await StopAsync(true);
            quit.Click += async (s, e) => await StopAsync(false);
            backup.Click += async (s, e) => await BackupAsync();
            menu.Opening += (s, e) => RefreshLogin(false);
            login.Click += (s, e) => RefreshLogin(true);
            updates.Click += async (s, e) => await CheckUpdatesAsync(true);
            daily.Tick += async (s, e) => await CheckUpdatesAsync(false);
            download.Click += (s, e) => OpenTarget(releaseUrl, false);
            data.Click += (s, e) => OpenTarget(paths.DataDir, true);
            logs.Click += (s, e) => OpenTarget(paths.LogsDir, true);
            SetState(State.Starting);
            Application.Idle += Start;
        }

        private void Start(object sender, EventArgs e)
        {
            Application.Idle -= Start;
            var ui = SynchronizationContext.Current;
            requests = ThreadPool.RegisterWaitForSingleObject(reopenRequest,
                (s, timedOut) => ui.Post(async _ => await OpenAsync(), null), null, Timeout.Infinite, false);
            lifetime = RunAsync(quietLogin);
        }

        private void SetState(State next)
        {
            state = next;
            string label;
            switch (state)
            {
                case State.Starting: label = "Starting..."; break;
                case State.Owned: label = "Running"; break;
                case State.External: label = "Running (started elsewhere)"; break;
                case State.Stopping: label = "Stopping..."; break;
                default: label = "Stopped"; break;
            }
            string title = (paths == null ? "Chavanni" : "Chavanni v" + paths.Version) + " - " + label;
            status.Text = title;
            tray.Text = title.Length <= 63 ? title : "Chavanni - " + label;
            bool running = state == State.Owned || state == State.External;
            open.Enabled = running && !opening;
            restart.Text = state == State.Stopped ? "Start server" : "Restart server";
            restart.Enabled = !backingUp && !opening && (state == State.Owned || state == State.Stopped);
            backup.Enabled = running && !backingUp;
            backup.Text = backingUp ? "Backing up..." : "Back up now";
            data.Enabled = logs.Enabled = paths != null;
            quit.Text = state == State.External ? "Quit launcher only" : "Quit Chavanni";
            quit.Enabled = state != State.Stopping && !backingUp;
        }

        private void Notify(string text, bool warning = true)
        {
            if (state != State.Stopping)
            {
                status.ToolTipText = text;
                tray.ShowBalloonTip(8000, "Chavanni", text, warning ? ToolTipIcon.Warning : ToolTipIcon.Info);
            }
        }

        private static bool LaunchError(Exception ex) =>
            ex is Win32Exception || ex is IOException || ex is InvalidDataException ||
            ex is SerializationException || ex is UnauthorizedAccessException;

        private async Task RunAsync(bool quiet)
        {
            SetState(State.Starting);
            status.ToolTipText = "";
            string problem = "Check your configuration and data folder permissions, then choose Start server.";
            try
            {
                var result = await PythonProcess.HelperAsync("desktop-helper paths", 120);
                if (state == State.Stopping) return;
                if (string.IsNullOrEmpty(result.Version) || !Path.IsPathRooted(result.DataDir) ||
                    !Path.IsPathRooted(result.ConfigDir) || !Path.IsPathRooted(result.LogsDir))
                {
                    problem = "Use absolute paths for the Chavanni data and config folders, then choose Start server.";
                    throw new InvalidDataException();
                }
                paths = result;
                problem = "The server stopped. Check desktop.log in the logs folder, then choose Start server.";
                using (server = PythonProcess.StartServer(paths.LogsDir, quiet))
                {
                    await server.ReadAsync(reply =>
                    {
                        if (state == State.Stopping) return;
                        switch (reply.Event)
                        {
                            case "starting":
                                SetState(State.Starting);
                                break;
                            case "ready":
                            case "reopened":
                                SetState(reply.Event == "ready" ? State.Owned : State.External);
                                if (!daily.Enabled)
                                {
                                    daily.Start();
                                    _ = CheckUpdatesAsync(false);
                                }
                                if (quiet && openWhenReady) _ = OpenAsync();
                                break;
                            case "browser_error":
                                Notify("Check your default browser, then choose Open Chavanni.");
                                break;
                            case "error":
                                if (reply.Message?.Contains("frontend assets") == true)
                                    problem = "The web interface is missing. Extract the complete Chavanni ZIP again.";
                                else if (reply.Message?.Contains("already running") == true ||
                                         reply.Message?.Contains("still running") == true)
                                    problem = "Close the other Chavanni server, then choose Start server.";
                                break;
                            default:
                                throw new InvalidDataException();
                        }
                    });
                }
            }
            catch (Exception ex) when (LaunchError(ex))
            {
                if (ex is Win32Exception)
                    problem = "Windows could not launch the bundled Python process. Check the extracted files and permissions.";
                if (state == State.External)
                    Notify("The other server is running. Check your default browser and try Open Chavanni.");
            }
            finally
            {
                server = null;
                openWhenReady = false;
                if (state != State.Stopping && state != State.External)
                {
                    SetState(State.Stopped);
                    Notify(problem);
                }
            }
        }

        private async Task StopAsync(bool startAgain)
        {
            if (state == State.Stopping || backingUp || (startAgain && state == State.External)) return;
            SetState(State.Stopping);
            server?.Stop();
            await lifetime;
            if (startAgain) lifetime = RunAsync(true);
            else ExitThread();
        }

        private async Task OpenAsync()
        {
            if (state == State.Starting) openWhenReady = true;
            if (!open.Enabled) return;
            opening = true;
            SetState(state);
            bool foundServer = false;
            try
            {
                var result = await PythonProcess.HelperAsync("start --desktop-pipe --reopen-only", 60,
                    reply => foundServer |= reply.Event == "reopened");
                if (result.Event != "reopened") throw new InvalidDataException();
            }
            catch (Exception ex) when (LaunchError(ex))
            {
                if (state == State.External && !foundServer) SetState(State.Stopped);
                Notify("Could not open Chavanni. Check the default browser and that the server is running.");
            }
            finally
            {
                opening = false;
                SetState(state);
            }
        }

        private async Task BackupAsync()
        {
            backingUp = true;
            SetState(state);
            try
            {
                var result = await PythonProcess.HelperAsync("desktop-helper backup", 120);
                if (result.Status == "skipped")
                    Notify("Leave Sample data mode before backing up your real portfolio.");
                else if (result.Status != "ok" || result.Summary?.Integrity != "ok")
                    throw new InvalidDataException();
                else if (result.Summary.SecondBackup?.Status == "failed")
                    Notify("Local backup saved. Check the second backup folder in Settings.");
                else
                    Notify("Verified backup saved to the backups folder.", false);
            }
            catch (Exception ex) when (LaunchError(ex))
            {
                Notify("Backup could not be verified. Check free disk space and folder permissions, then retry.");
            }
            finally
            {
                backingUp = false;
                SetState(state);
            }
        }

        private async Task CheckUpdatesAsync(bool manual)
        {
            if (!updates.Enabled || state == State.Stopping) return;
            updates.Enabled = false;
            try
            {
                var result = await PythonProcess.HelperAsync(
                    "desktop-helper check-update" + (manual ? " --force" : ""), 60);
                if (state == State.Stopping) return;
                download.Visible = false;
                updates.ToolTipText = "";
                if (result.Disabled)
                {
                    if (manual) Notify("Update checks are disabled in Sample data mode or by configuration.", false);
                }
                else if (result.Error != null || result.UpdateAvailable == null ||
                         !Regex.IsMatch(result.LatestVersion ?? "", @"\A[0-9]+\.[0-9]+\.[0-9]+\z") ||
                         result.ReleaseUrl != ReleasePrefix + result.LatestVersion)
                    throw new InvalidDataException();
                else if (result.UpdateAvailable == true)
                {
                    releaseUrl = result.ReleaseUrl;
                    download.Text = "View release v" + result.LatestVersion;
                    download.Visible = true;
                    if (manual) Notify("An update is available. Choose " + download.Text + " in the tray menu.", false);
                }
                else if (manual) Notify("Chavanni is up to date.", false);
            }
            catch (Exception ex) when (LaunchError(ex))
            {
                updates.ToolTipText = "Could not check for updates. Check your connection and try again.";
                if (manual) Notify(updates.ToolTipText);
            }
            finally
            {
                updates.Enabled = true;
            }
        }

        private void RefreshLogin(bool toggle)
        {
            string command = "\"" + Application.ExecutablePath + "\" --no-browser";
            try
            {
                using (var key = toggle ? Registry.CurrentUser.CreateSubKey(RunKey) : Registry.CurrentUser.OpenSubKey(RunKey))
                {
                    object current = key?.GetValue(LoginName, null, RegistryValueOptions.DoNotExpandEnvironmentNames);
                    login.Checked = string.Equals(current as string, command, StringComparison.OrdinalIgnoreCase);
                    login.Enabled = true;
                    if (!toggle) return;
                    if (login.Checked)
                        key.DeleteValue(LoginName);
                    else if (current != null)
                    {
                        Notify("Another copy has a startup entry. Turn off Start at login in that copy first.");
                        return;
                    }
                    else if (command.Length > 260)
                    {
                        Notify("The startup path is too long. Move the extracted app to a shorter path.");
                        return;
                    }
                    else
                        key.SetValue(LoginName, command, RegistryValueKind.String);
                    login.Checked = !login.Checked;
                }
            }
            catch (Exception ex) when (ex is SecurityException || ex is UnauthorizedAccessException || ex is IOException)
            {
                login.Enabled = false;
                Notify("Windows blocked access to Start at login. Check your startup app permissions.");
            }
        }

        private void OpenTarget(string target, bool folder)
        {
            if (folder && !Directory.Exists(target))
            {
                Notify("This folder isn't available. Check that the server has started.");
                return;
            }
            try
            {
                Process.Start(new ProcessStartInfo(target) { UseShellExecute = true })?.Dispose();
            }
            catch (Win32Exception)
            {
                Notify(folder ? "Could not open this folder in Explorer." : "Check your default browser and try again.");
            }
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing)
            {
                Application.Idle -= Start;
                daily.Dispose();
                requests?.Unregister(null);
                tray.Visible = false;
                tray.Icon?.Dispose();
                tray.Dispose();
                menu.Dispose();
                server?.Dispose();
            }
            base.Dispose(disposing);
        }
    }
}
