using System;
using System.ComponentModel;
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;

namespace Chavanni
{
    internal static class ProcessJob
    {
        private const int JobObjectExtendedLimitInformation = 9;
        private const uint SilentBreakawayOk = 0x1000;
        private const uint KillOnJobClose = 0x2000;

        [StructLayout(LayoutKind.Sequential)]
        private struct ExtendedLimits
        {
            public long PerProcessUserTimeLimit, PerJobUserTimeLimit;
            public uint LimitFlags;
            public UIntPtr MinimumWorkingSetSize, MaximumWorkingSetSize;
            public uint ActiveProcessLimit;
            public UIntPtr Affinity;
            public uint PriorityClass, SchedulingClass;
            public ulong ReadOperations, WriteOperations, OtherOperations;
            public ulong ReadBytes, WriteBytes, OtherBytes;
            public UIntPtr ProcessMemoryLimit, JobMemoryLimit, PeakProcessMemory, PeakJobMemory;
        }

        [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
        private static extern SafeFileHandle CreateJobObject(IntPtr attributes, string name);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool SetInformationJobObject(
            SafeFileHandle job, int infoClass, ref ExtendedLimits limits, int length);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool AssignProcessToJobObject(SafeFileHandle job, SafeProcessHandle process);

        internal static SafeFileHandle Create()
        {
            // Only the immediate Python process belongs here. Browsers must survive Quit
            // and parser workers are managed by the backend's own, more restrictive jobs.
            var limits = new ExtendedLimits { LimitFlags = KillOnJobClose | SilentBreakawayOk };
            var job = CreateJobObject(IntPtr.Zero, null);
            if (job.IsInvalid || !SetInformationJobObject(job, JobObjectExtendedLimitInformation,
                                                         ref limits, Marshal.SizeOf(limits)))
            {
                var error = new Win32Exception();
                job.Dispose();
                throw error;
            }
            return job;
        }

        internal static void Assign(SafeFileHandle job, SafeProcessHandle process)
        {
            if (!AssignProcessToJobObject(job, process))
                throw new Win32Exception();
        }
    }
}
