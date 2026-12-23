# The Fletchery queue from the command line: one heavy job at a time on this PC, for every project. docs/QUEUE.md
#
#   fletchery-queue.ps1 status [-Json]
#   fletchery-queue.ps1 run -Purpose "nightly build" [-Project name] -Executable <program> [-Arguments "<its arguments>"]
#                           [-WorkingDirectory <folder>] [-Workspace <folder>] [-WaitMinutes 480] [-StallMinutes 30 -Watch <file or folder>]
#   fletchery-queue.ps1 take -Purpose "..." -ProcessId <the process that does the work> [-Project name] [-Workspace <folder>]
#   fletchery-queue.ps1 release -Token <token from take>
#   fletchery-queue.ps1 setup -Folder <folder> | -New [-Replace]     once per machine: writes ProgramData\Fletchery\queue.json
#   fletchery-queue.ps1 reclaim                                      clears a hold whose process is gone, if it is safe
#
# Exit codes: 0 done, 2 the PC was in use or the queue could not be used (nothing ran), 1 anything else. `run` answers
# with the program's own code. `run` holds the PC for exactly as long as the program runs, and everything the program
# started ends with it, even when this script is killed. The next run then clears the hold by itself.
param(
    [Parameter(Position = 0)][ValidateSet('status', 'run', 'take', 'release', 'setup', 'reclaim')][string]$Command = 'status',
    [string]$Purpose = '', [string]$Project = '', [string]$Executable = '', [string]$Arguments = '', [string]$WorkingDirectory = '',
    [string]$Workspace = '', [double]$WaitMinutes = -1, [double]$PollSeconds = 5, [ValidateSet('build', 'normal')][string]$Rank = 'normal',
    [double]$StallMinutes = 0, [string]$Watch = '', [int]$ProcessId = 0, [string]$Token = '',
    [string]$Folder = '', [string]$LeaseFile = '', [switch]$New, [switch]$Replace, [switch]$Json
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
Import-Module (Join-Path $PSScriptRoot 'FletcheryQueue.psm1') -Force -DisableNameChecking

function Stop-WithError($Record) {
    [Console]::Error.WriteLine($Record.Exception.Message)
    if ($Record.FullyQualifiedErrorId -like 'FletcheryQueue*') { Write-Host 'RESULT: NO RESULT. Nothing was started.'; exit 2 }
    exit 1
}
function Get-WorkFolders([string]$Fallback) {
    # The folders this job works in. They decide when a hold left by a crash is safe to clear, so a whole drive is refused.
    $List = @(($Workspace -split ';') | Where-Object { $_.Trim() } | ForEach-Object { $_.Trim() })
    if (-not $List.Count -and $Fallback) { $List = @($Fallback) }
    foreach ($Item in $List) {
        if (-not [IO.Path]::IsPathRooted($Item) -or [IO.Path]::GetPathRoot($Item).TrimEnd('\') -eq $Item.TrimEnd('\', '/')) { throw "-Workspace needs the full path of the folder the job works in, not $Item." }
    }
    if (-not $List.Count) { throw '-Workspace is needed: the folder the job works in.' }
    return , $List
}
function Get-WatchStamp([string]$Path) {
    # Changes when a watched file, or any file in a watched folder, does.
    $Newest = 0; $Size = 0
    foreach ($One in @(($Path -split ';') | Where-Object { $_ })) {
        foreach ($File in @(Get-ChildItem -LiteralPath $One -Recurse -File -ErrorAction SilentlyContinue)) {
            $Newest = [Math]::Max($Newest, $File.LastWriteTimeUtc.Ticks); $Size += $File.Length
        }
    }
    return "$Newest/$Size"
}

try {
    if ($Command -eq 'setup') {
        if ([bool]$Folder -eq [bool]$New) { throw 'Say which: -Folder <the folder this machine''s tools already use>, or -New when no tool has used a queue here before.' }
        if ($New) { $Folder = Get-FletcheryQueueDefaultFolder }
        $File = Set-FletcheryQueueFolder -Folder $Folder -Replace:$Replace
        Write-Host "This machine's Fletchery queue is in $Folder (written to $File)."
        exit 0
    }
    $Paths = Get-FletcheryQueuePaths -LeaseFile $LeaseFile -Folder $Folder
    $RankNumber = @{ build = 1; normal = 2 }[$Rank]

    if ($Command -eq 'status') {
        $Status = Get-FletcheryQueueStatus $Paths
        if ($Json) { $Status | ConvertTo-Json -Depth 4; exit 0 }
        Write-Host "$($Status.machine): $(if ($Status.free) { 'free' } else { "in use by $($Status.holder)" })$(if ($Status.holderAlive -eq $false) { '. Its process is gone; the next run clears it' })"
        if ($Status.priority) { Write-Host "Next: $($Status.priority)" }
        $Place = 0
        foreach ($Item in $Status.waiting) { $Place++; Write-Host ("  {0}. {1}{2}{3}" -f $Place, $Item.purpose, $(if ($Item.project) { " for $($Item.project)" }), $(if ($Item.rank -eq 0) { ' [priority]' } elseif ($Item.rank -eq 1) { ' [build]' })) }
        if (-not $Place) { Write-Host 'Nobody is waiting.' }
        exit 0
    }
    if ($Command -eq 'reclaim') {
        $Said = Clear-FletcheryQueueStaleHold -LeaseFile $Paths.LeaseFile
        Write-Host $(if ($Said) { $Said } else { 'Nothing to clear.' })
        exit 0
    }
    if ($Command -eq 'release') {
        if (-not $Token) { throw '-Token is needed: the one take printed.' }
        if (Remove-FletcheryQueueHold -LeaseFile $Paths.LeaseFile -Token $Token) { Write-Host 'The PC is free.'; exit 0 }
        Write-Host 'That hold is already gone or belongs to someone else; nothing was released.'
        exit 1
    }
    if (-not $Purpose) { throw '-Purpose is needed: say in plain words what this is, for whoever waits.' }
    if ($Command -eq 'take') {
        if ($ProcessId -le 0) { throw '-ProcessId is needed: the hold lasts as long as that process. To hold the PC for one command, use run.' }
        $Hold = Enter-FletcheryQueue -Paths $Paths -Purpose $Purpose -Project $Project -Workspace (Get-WorkFolders '') -WaitMinutes $WaitMinutes -PollSeconds $PollSeconds -Rank $RankNumber -ProcessId $ProcessId
        if ($Hold.Nested) { Write-Output 'TOKEN:'; exit 0 }   # a parent has the PC: there is nothing to release
        Write-Output "TOKEN:$($Hold.Token)"
        exit 0
    }

    # run
    if (-not $Executable) { throw '-Executable is needed: the program to run.' }
    $Executable = (Get-Command $Executable -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
    if (-not $WorkingDirectory) { $WorkingDirectory = (Get-Location -PSProvider FileSystem).Path }
    $WorkingDirectory = (Resolve-Path -LiteralPath $WorkingDirectory).ProviderPath
    if ($StallMinutes -gt 0 -and -not $Watch) { throw '-StallMinutes needs -Watch: the log file or folder that shows the job is moving.' }
    $Folders = Get-WorkFolders $WorkingDirectory
    if (-not ('FletcheryQueueJob' -as [type])) {
        # A Windows job object: the program and everything it starts end when this process ends, however it ends. The
        # program starts suspended, so nothing can escape before it is in the job. It keeps this console: no new window.
        Add-Type -TypeDefinition @'
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;
using System.Text;
public static class FletcheryQueueJob {
    [StructLayout(LayoutKind.Sequential, CharSet=CharSet.Unicode)]
    struct Startup { public int size; public string reserved, desktop, title; public int x,y,cx,cy,xc,yc,fill,flags; public short show, reservedSize; public IntPtr reservedPtr, input, output, error; }
    [StructLayout(LayoutKind.Sequential)]
    struct ProcessInfo { public IntPtr process, thread; public uint pid, tid; }
    [StructLayout(LayoutKind.Sequential)]
    struct BasicLimit { public long processTime, jobTime; public uint flags; public UIntPtr minWorking, maxWorking; public uint active; public UIntPtr affinity; public uint priority, scheduling; }
    [StructLayout(LayoutKind.Sequential)]
    struct Io { public ulong readOps, writeOps, otherOps, readBytes, writeBytes, otherBytes; }
    [StructLayout(LayoutKind.Sequential)]
    struct Limits { public BasicLimit basic; public Io io; public UIntPtr processMemory, jobMemory, peakProcess, peakJob; }
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)] static extern IntPtr CreateJobObject(IntPtr attributes, string name);
    [DllImport("kernel32.dll", SetLastError=true)] static extern bool SetInformationJobObject(IntPtr job, int kind, ref Limits limits, uint size);
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)] static extern bool CreateProcess(string app, StringBuilder command, IntPtr pa, IntPtr ta, bool inherit, uint flags, IntPtr env, string cwd, ref Startup startup, out ProcessInfo process);
    [DllImport("kernel32.dll", SetLastError=true)] static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);
    [DllImport("kernel32.dll", SetLastError=true)] static extern uint ResumeThread(IntPtr thread);
    [DllImport("kernel32.dll")] static extern bool TerminateProcess(IntPtr process, uint code);
    [DllImport("kernel32.dll")] static extern bool GetLogicalProcessorInformationEx(int kind, byte[] data, ref int size);
    [DllImport("kernel32.dll")] static extern bool GetProcessAffinityMask(IntPtr process, out UIntPtr mask, out UIntPtr system);
    [DllImport("kernel32.dll")] static extern bool SetProcessAffinityMask(IntPtr process, UIntPtr mask);
    // On a CPU with two kinds of cores Windows runs hidden work on the slow ones alone, even when they are full. The
    // program gets the fast ones, and what it starts inherits that (machine_queue.py, use_fast_cores).
    static void UseFastCores(IntPtr process) {
        int size = 0; GetLogicalProcessorInformationEx(0, null, ref size);
        if (size <= 0) return;
        byte[] data = new byte[size];
        if (!GetLogicalProcessorInformationEx(0, data, ref size)) return;
        ulong fast = 0; int best = -1, least = 256;
        for (int at = 0; at + 48 <= size; at += BitConverter.ToInt32(data, at + 4)) {
            if (BitConverter.ToUInt16(data, at + 40) != 0) return; // more than one processor group
            int kind = data[at + 9]; ulong mask = BitConverter.ToUInt64(data, at + 32);
            if (kind < least) least = kind;
            if (kind > best) { best = kind; fast = 0; }
            if (kind == best) fast |= mask;
        }
        UIntPtr now, system;
        if (least == best || !GetProcessAffinityMask(process, out now, out system) || (now.ToUInt64() & fast) != fast) return;
        SetProcessAffinityMask(process, new UIntPtr(fast));
    }
    [DllImport("kernel32.dll")] static extern bool GetExitCodeProcess(IntPtr process, out uint code);
    [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr handle);
    static IntPtr job = IntPtr.Zero, running = IntPtr.Zero;
    static void Check(bool ok) { if (!ok) throw new Win32Exception(Marshal.GetLastWin32Error()); }
    // Makes the job object, under a name the hold can give to whoever finds this run gone. Its only handle is this
    // process's: no attributes means that no child inherits it, or the job would outlive this process.
    public static string Create() {
        string name = "Global\\FletcheryQueue-" + Guid.NewGuid().ToString("N");
        job = CreateJobObject(IntPtr.Zero, name);
        int error = Marshal.GetLastWin32Error();
        if (job == IntPtr.Zero || error == 183) throw new Win32Exception(error); // 183: someone else's has this name
        Limits limits = new Limits(); limits.basic.flags = 0x2000; // JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        Check(SetInformationJobObject(job, 9, ref limits, (uint)Marshal.SizeOf(typeof(Limits))));
        return name;
    }
    public static int Start(string executable, string arguments, string directory) {
        if (job == IntPtr.Zero) throw new InvalidOperationException("There is no job object to start the program in.");
        Startup startup = new Startup(); startup.size = Marshal.SizeOf(typeof(Startup));
        ProcessInfo p;
        Check(CreateProcess(executable, new StringBuilder("\"" + executable + "\" " + arguments), IntPtr.Zero, IntPtr.Zero, true, 0x4, IntPtr.Zero, directory, ref startup, out p));
        running = p.process;
        try { Check(AssignProcessToJobObject(job, p.process)); UseFastCores(p.process); if (ResumeThread(p.thread) == 0xffffffff) throw new Win32Exception(Marshal.GetLastWin32Error()); }
        catch { TerminateProcess(p.process, 1); throw; }
        finally { CloseHandle(p.thread); }
        return (int)p.pid;
    }
    public static int ExitCode() { uint code; Check(GetExitCodeProcess(running, out code)); return unchecked((int)code); }
    public static void End() { // also ends what the program left behind
        if (job != IntPtr.Zero) { CloseHandle(job); job = IntPtr.Zero; }
        if (running != IntPtr.Zero) { CloseHandle(running); running = IntPtr.Zero; }
    }
}
'@
    }
    # The job object is there before the hold that names it, and the program starts only after both. So wherever this
    # process is killed, a hold without its job object means that nothing of this run goes on. (Killed in the instant
    # between making the program and putting it in the job, it leaves a suspended process that never runs.)
    $Bound = [FletcheryQueueJob]::Create()
    $Hold = Enter-FletcheryQueue -Paths $Paths -Purpose $Purpose -Project $Project -Workspace $Folders -WaitMinutes $WaitMinutes -PollSeconds $PollSeconds -Rank $RankNumber -Bound $Bound
    $Code = 1
    try {
        $Id = [FletcheryQueueJob]::Start($Executable, $Arguments, $WorkingDirectory)
        $Process = $null
        try { $Process = [Diagnostics.Process]::GetProcessById($Id) } catch [ArgumentException] { $Process = $null }   # it has ended already
        if ($Process -and $StallMinutes -gt 0) {
            $script:Stamp = Get-WatchStamp $Watch
            $Moved = { $Next = Get-WatchStamp $Watch; $Changed = $Next -ne $script:Stamp; $script:Stamp = $Next; $Changed }
            $Interval = [Math]::Min(60, [Math]::Max(1, $StallMinutes * 15))
            if (Wait-FletcheryQueue -Process $Process -Progress $Moved -StallMinutes $StallMinutes -IntervalSeconds $Interval) { $Code = 1 } else { $Code = [FletcheryQueueJob]::ExitCode() }
        } else {
            if ($Process) { while (-not $Process.WaitForExit(1000)) { } }   # short waits, so Ctrl+C still gives the PC back
            $Code = [FletcheryQueueJob]::ExitCode()
        }
    } finally {
        [FletcheryQueueJob]::End()
        Exit-FletcheryQueue $Hold
    }
    exit $Code
} catch { Stop-WithError $_ }
