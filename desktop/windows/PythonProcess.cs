using System;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Runtime.Serialization;
using System.Runtime.Serialization.Json;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using Microsoft.Win32.SafeHandles;

namespace Chavanni
{
    [DataContract]
    internal sealed class Reply
    {
        [DataMember(Name = "event")] public string Event { get; set; }
        [DataMember(Name = "message")] public string Message { get; set; }
        [DataMember(Name = "version")] public string Version { get; set; }
        [DataMember(Name = "data_dir")] public string DataDir { get; set; }
        [DataMember(Name = "config_dir")] public string ConfigDir { get; set; }
        [DataMember(Name = "logs_dir")] public string LogsDir { get; set; }
        [DataMember(Name = "status")] public string Status { get; set; }
        [DataMember(Name = "summary")] public Reply Summary { get; set; }
        [DataMember(Name = "integrity")] public string Integrity { get; set; }
        [DataMember(Name = "second_backup")] public Reply SecondBackup { get; set; }
        [DataMember(Name = "error")] public string Error { get; set; }
        [DataMember(Name = "disabled")] public bool Disabled { get; set; }
        [DataMember(Name = "update_available")] public bool? UpdateAvailable { get; set; }
        [DataMember(Name = "latest_version")] public string LatestVersion { get; set; }
        [DataMember(Name = "release_url")] public string ReleaseUrl { get; set; }

        internal static Reply Parse(string line)
        {
            using (var input = new MemoryStream(Encoding.UTF8.GetBytes(line)))
            {
                var serializer = new DataContractJsonSerializer(typeof(Reply));
                return (Reply)serializer.ReadObject(input) ?? throw new InvalidDataException();
            }
        }
    }

    internal sealed class PythonProcess : IDisposable
    {
        private readonly Process child;
        private readonly SafeFileHandle job;
        private readonly Timer deadline;

        private PythonProcess(string arguments)
        {
            string root = AppDomain.CurrentDomain.BaseDirectory;
            var info = new ProcessStartInfo(Path.Combine(root, "python", "python.exe"),
                                            "-I -B -X utf8 -m chavanni " + arguments)
            {
                WorkingDirectory = root,
                UseShellExecute = false,
                CreateNoWindow = true,
                RedirectStandardInput = true,
                RedirectStandardOutput = true,
                RedirectStandardError = true,
                StandardOutputEncoding = Encoding.UTF8,
                StandardErrorEncoding = Encoding.UTF8
            };
            foreach (string key in new[] { "PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV", "__PYVENV_LAUNCHER__" })
                info.EnvironmentVariables.Remove(key);

            job = ProcessJob.Create();
            try
            {
                child = Process.Start(info);
                try
                {
                    ProcessJob.Assign(job, child.SafeHandle);
                }
                catch (Win32Exception)
                {
                    if (!child.HasExited)
                    {
                        child.Kill();
                        child.WaitForExit(2000);
                        throw;
                    }
                }
                deadline = new Timer(_ => job.Dispose(), null, Timeout.Infinite, Timeout.Infinite);
            }
            catch
            {
                job.Dispose();
                child?.Dispose();
                throw;
            }
        }

        internal static PythonProcess StartServer(string logsDir, bool quiet)
        {
            // The only variable argument is a Windows file name, never a command or a directory.
            string file = Path.GetFullPath(Path.Combine(logsDir, "desktop.log"));
            return new PythonProcess("start --desktop-pipe --log-file \"" + file + "\"" +
                                     (quiet ? " --no-browser" : ""));
        }

        internal static async Task<Reply> HelperAsync(string arguments, int seconds, Action<Reply> onStatus = null)
        {
            using (var helper = new PythonProcess(arguments))
            {
                helper.deadline.Change(TimeSpan.FromSeconds(seconds), Timeout.InfiniteTimeSpan);
                helper.child.StandardInput.Close();
                return await helper.ReadAsync(onStatus);
            }
        }

        internal async Task<Reply> ReadAsync(Action<Reply> onStatus)
        {
            // Never copy human diagnostics into a dialog or another, unprotected log.
            Task diagnostics = child.StandardError.BaseStream.CopyToAsync(Stream.Null);
            Task<Reply> output = ReadRepliesAsync(onStatus);
            Task exited = Task.Run(() => child.WaitForExit());
            if (await Task.WhenAny(output, exited) == output)
                await output; // Don't wait for a misbehaving child after a protocol error.
            await exited;
            // A browser may still hold a copy of a standard handle. Wait for buffered
            // messages but never wait for another process to close that handle.
            Task drained = Task.WhenAll(output, diagnostics);
            if (await Task.WhenAny(drained, Task.Delay(2000)) != drained)
                throw new IOException("Desktop pipes did not close.");
            await drained;
            if (child.ExitCode != 0)
                throw new InvalidDataException();
            return await output;
        }

        private async Task<Reply> ReadRepliesAsync(Action<Reply> onStatus)
        {
            Reply last = null;
            string line;
            while ((line = await child.StandardOutput.ReadLineAsync()) != null)
            {
                last = Reply.Parse(line);
                onStatus?.Invoke(last);
            }
            return last ?? throw new InvalidDataException();
        }

        internal void Stop()
        {
            deadline.Change(TimeSpan.FromSeconds(20), Timeout.InfiniteTimeSpan);
            // EOF is the cooperative shutdown command, including during startup.
            child.StandardInput.Close();
        }

        public void Dispose()
        {
            deadline.Dispose();
            job.Dispose();
            child.Dispose();
        }
    }
}
