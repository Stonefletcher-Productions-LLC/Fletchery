# FletcheryQueue-Version: 1.2.1
# The Fletchery queue: one heavy job at a time on this PC, across every project. docs/QUEUE.md explains it.
#
# This file is self-contained (Windows PowerShell 5.1 or newer, no other file needed), so a project may carry its own
# copy. Every copy, and fletchery/machine_queue.py, reads and writes the same files in one folder per machine:
#
#   heavy.json                who has the PC. Created atomically (CreateNew); the PC is free when it does not exist.
#   heavy.queue\*.json        who waits, one ticket each. The file name is the order: rank, then UTC time.
#                             Rank 0 goes first (priority work), 1 is a build, 2 is everything else. A ticket counts
#                             only while its owner keeps it fresh (3 minutes).
#   heavy.round-waiting.json  the priority marker: while fresh, new ordinary work does not start.
#   machine.json              optional settings of this machine, read by some tools. Never written here.
#
# The file names and the fields are format 1, shared with older lane scripts that take the same lock. Only add fields.
#
# Safety rules. Anything that cannot be read or taken is treated as "in use": nothing starts. A hold never expires by
# time. It is reclaimed only when its process is gone (process ID and start time) and nothing still runs from, or locks
# binaries in, the folders it named. Release needs the hold's own token.
#
# A hold with "bound" was taken by `fletchery-queue.ps1 run`. It names the Windows job object the run's program is in,
# which Windows ends together with the run. When both the run and that object are gone, so is all the work, and the
# folders prove nothing more: another program that only names them must not keep the PC taken for everyone.
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$script:FreshMinutes = 3.0
$script:DefaultWaitMinutes = 480.0      # one job can keep the PC for hours; machine_queue.py has the same
$script:ReportMinutes = 5.0            # a waiting run says where it stands at least this often
$script:SettleMilliseconds = 2000     # between the two looks at a killed run's job object
$script:BoundName = '^Global\\FletcheryQueue-[0-9a-f]{32}$'
$script:TicketName = '^[0-9]-\d{8}T\d{13}Z-[0-9a-f]+\.json$'
# New variable -> the older name that still works.
$script:Alias = @{
    LEASE = 'LS_HEAVY_LEASE'; HOLD = 'LS_LANE_HOLD'; TICKETS = 'LS_LANE_QUEUE'; PRIORITY = 'LS_ROUND_MARKER'
    MACHINE = 'LS_LANE_MACHINE'; PURPOSE = 'LS_LANE_PURPOSE'; WAIT_MINUTES = 'LS_LANE_WAIT_MINUTES'
    IN_CI = 'LS_LANE_QUEUE_IN_CI'; STALL_MINUTES = 'LS_CI_STALL_MINUTES'
}

# ---- small helpers ----
function Get-Field($Record, [string]$Name) {
    # A field of a JSON record, or $null when the record does not have it.
    if ($null -eq $Record) { return $null }
    $Property = $Record.PSObject.Properties[$Name]
    if ($Property) { return $Property.Value }
    return $null
}

function New-QueueError([string]$Message, [string]$Id, [string]$Why = '') {
    $Exception = New-Object System.InvalidOperationException $Message
    $Exception.Data['Why'] = $Why
    return (New-Object System.Management.Automation.ErrorRecord $Exception, $Id, ([System.Management.Automation.ErrorCategory]::ResourceBusy), $null)
}

function Get-RealPath([string]$Path) {
    # The path with junctions and symbolic links followed, so two spellings of one folder compare equal.
    $Full = [IO.Path]::GetFullPath($Path)
    for ($Round = 0; $Round -lt 16; $Round++) {
        $Root = [IO.Path]::GetPathRoot($Full); $Walk = $Root; $Changed = $false
        $Parts = @($Full.Substring($Root.Length).Split([char[]]'\/', [StringSplitOptions]::RemoveEmptyEntries))
        for ($i = 0; $i -lt $Parts.Count; $i++) {
            $Walk = Join-Path $Walk $Parts[$i]
            $Item = Get-Item -LiteralPath $Walk -Force -ErrorAction SilentlyContinue
            if (-not $Item -or -not ($Item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { continue }
            $Target = [string](@(Get-Field $Item 'Target') | Select-Object -First 1)
            if (-not $Target) { continue }
            if (-not [IO.Path]::IsPathRooted($Target)) { $Target = Join-Path (Split-Path -Parent $Walk) $Target }
            $Rest = @($Parts | Select-Object -Skip ($i + 1))
            $Full = [IO.Path]::GetFullPath((@($Target) + $Rest) -join '\')
            $Changed = $true
            break
        }
        if (-not $Changed) { break }
    }
    return $Full.TrimEnd('\')
}

function Test-SamePath([string]$One, [string]$Two) {
    return [string]::Equals((Get-RealPath $One), (Get-RealPath $Two), [StringComparison]::OrdinalIgnoreCase)
}

function Get-FletcheryQueueSetting {
    # FLETCHERY_QUEUE_<Name>, else its older name, else ''. For a path, two different values are an error: guessing
    # wrong would start a second heavy job beside the first.
    param([Parameter(Mandatory)][string]$Name, [switch]$Path)
    $New = [string][Environment]::GetEnvironmentVariable("FLETCHERY_QUEUE_$Name")
    $Old = ''
    if ($script:Alias.ContainsKey($Name)) { $Old = [string][Environment]::GetEnvironmentVariable($script:Alias[$Name]) }
    if ($Path -and $New -and $Old -and -not (Test-SamePath $New $Old)) {
        throw (New-QueueError "FLETCHERY_QUEUE_$Name ($New) and $($script:Alias[$Name]) ($Old) name different places. Nothing starts until only one is set or both agree." 'FletcheryQueueConflict')
    }
    if ($New) { return $New }
    return $Old
}

# ---- where the queue is ----
function Get-FletcheryQueueConfigFile {
    # The one setting per machine, for every account and project on it.
    $Base = [string]$env:ProgramData
    if (-not $Base) { throw (New-QueueError 'ProgramData is not set, so this machine''s queue settings cannot be found.' 'FletcheryQueueNotSetUp') }
    return (Join-Path $Base 'Fletchery\queue.json')
}

function Get-FletcheryQueueDefaultFolder { return (Join-Path (Split-Path -Parent (Get-FletcheryQueueConfigFile)) 'queue') }

function Read-QueueConfigFolder {
    # The folder in queue.json, or '' when there is no such file. A file that is there but wrong is an error.
    $File = Get-FletcheryQueueConfigFile
    if (-not (Test-Path -LiteralPath $File)) { return '' }
    $Folder = ''
    try { $Folder = [string](Get-Field ([IO.File]::ReadAllText($File) | ConvertFrom-Json) 'folder') }
    catch { throw (New-QueueError "$File cannot be read ($($_.Exception.Message)). Fix it before any heavy work starts." 'FletcheryQueueConflict') }
    if ($Folder -notmatch '^[A-Za-z]:[\\/]') { throw (New-QueueError "$File needs ""folder"": a full path on a drive of this PC, such as ""C:\\ProgramData\\Fletchery\\queue""." 'FletcheryQueueConflict') }
    return [IO.Path]::GetFullPath($Folder).TrimEnd('\')
}

function Get-FletcheryQueuePaths {
    # Where this machine's queue is. In order: what the caller names, FLETCHERY_QUEUE_FOLDER or FLETCHERY_QUEUE_LEASE
    # (or the older LS_HEAVY_LEASE), queue.json, and last -LegacyFolder.
    #
    # With none of them this throws, on purpose. A machine that was used before may have its queue anywhere, and a
    # quiet default would be a second lock beside the real one. `fletchery-queue.ps1 setup` writes queue.json once.
    #
    # -LegacyFolder is for a project whose older scripts have a folder built in. It is used while the machine has no
    # queue.json. When queue.json names another folder while the old one still exists, that is an error: branches with
    # the old scripts would take the other lock.
    param([string]$LeaseFile = '', [string]$Folder = '', [string]$LegacyFolder = '')
    $Source = 'the caller'; $Tickets = ''; $Marker = ''
    if ($LeaseFile -and $Folder -and -not (Test-SamePath (Split-Path -Parent $LeaseFile) $Folder)) {
        throw (New-QueueError "The hold file $LeaseFile is not in the queue folder $Folder." 'FletcheryQueueConflict')
    }
    if (-not $LeaseFile -and $Folder) { $LeaseFile = Join-Path $Folder 'heavy.json' }
    if (-not $LeaseFile) {
        $EnvFolder = Get-FletcheryQueueSetting FOLDER
        $LeaseFile = Get-FletcheryQueueSetting LEASE -Path
        if ($EnvFolder -and $LeaseFile -and -not (Test-SamePath (Split-Path -Parent $LeaseFile) $EnvFolder)) {
            throw (New-QueueError "FLETCHERY_QUEUE_FOLDER ($EnvFolder) and the hold file $LeaseFile name different places. Nothing starts until they agree." 'FletcheryQueueConflict')
        }
        if (-not $LeaseFile -and $EnvFolder) { $LeaseFile = Join-Path $EnvFolder 'heavy.json' }
        if ($LeaseFile) { $Source = 'the environment' }
        $Tickets = Get-FletcheryQueueSetting TICKETS -Path
        $Marker = Get-FletcheryQueueSetting PRIORITY -Path
    }
    if (-not $LeaseFile) {
        $Configured = Read-QueueConfigFolder
        if ($Configured) {
            if ($LegacyFolder -and (Test-Path -LiteralPath $LegacyFolder) -and -not (Test-SamePath $Configured $LegacyFolder)) {
                throw (New-QueueError "$(Get-FletcheryQueueConfigFile) names $Configured, but older scripts on this machine still use $LegacyFolder. Two folders are two locks, so nothing starts. Run: fletchery-queue.ps1 setup -Folder ""$LegacyFolder"" -Replace" 'FletcheryQueueConflict')
            }
            $LeaseFile = Join-Path $Configured 'heavy.json'; $Source = Get-FletcheryQueueConfigFile
        }
    }
    if (-not $LeaseFile -and $LegacyFolder) { $LeaseFile = Join-Path $LegacyFolder 'heavy.json'; $Source = 'the folder this project always used' }
    if (-not $LeaseFile) {
        throw (New-QueueError ("The Fletchery queue is not set up on this machine, so nothing starts. Once per machine, run: " +
            "fletchery-queue.ps1 setup -Folder <the folder this machine's tools already use>, or, only when no tool has used a queue here before: " +
            "fletchery-queue.ps1 setup -New") 'FletcheryQueueNotSetUp')
    }
    if (-not [IO.Path]::IsPathRooted($LeaseFile)) { throw (New-QueueError "The queue's hold file must be a full path, not $LeaseFile." 'FletcheryQueueConflict') }
    $Home1 = Split-Path -Parent $LeaseFile
    $Machine = Get-FletcheryQueueSetting MACHINE
    if (-not $Tickets) { $Tickets = Join-Path $Home1 'heavy.queue' }
    if (-not $Marker) { $Marker = Join-Path $Home1 'heavy.round-waiting.json' }
    if (-not $Machine) { $Machine = Join-Path $Home1 'machine.json' }
    return [pscustomobject]@{ Folder = $Home1; LeaseFile = $LeaseFile; Tickets = $Tickets; Priority = $Marker; Machine = $Machine; Source = $Source }
}

function Set-FletcheryQueueFolder {
    # Writes this machine's queue.json. Refuses to change an existing setting without -Replace, and never while the
    # queue it would leave is in use.
    param([Parameter(Mandatory)][string]$Folder, [switch]$Replace)
    if ($Folder -notmatch '^[A-Za-z]:[\\/]') { throw 'Give a full path on a drive of this PC.' }
    $Folder = [IO.Path]::GetFullPath($Folder).TrimEnd('\')
    $File = Get-FletcheryQueueConfigFile
    $Now = ''
    try { $Now = Read-QueueConfigFolder } catch { if (-not $Replace) { throw } }
    if ($Now -and -not (Test-SamePath $Now $Folder)) {
        if (-not $Replace) { throw "$File already names $Now. Pass -Replace to change it." }
        if (Test-Path -LiteralPath (Join-Path $Now 'heavy.json')) { throw "The queue in $Now is in use. Change the folder when the PC is free." }
    }
    [void][IO.Directory]::CreateDirectory($Folder)
    [void][IO.Directory]::CreateDirectory((Split-Path -Parent $File))
    $Settings = [ordered]@{ schemaVersion = 1; folder = $Folder }      # and the machine's other settings stay (backgroundThreads)
    try { foreach ($Item in ([IO.File]::ReadAllText($File) | ConvertFrom-Json).PSObject.Properties) { if (-not $Settings.Contains($Item.Name)) { $Settings[$Item.Name] = $Item.Value } } } catch { }
    $Temp = "$File.$PID.tmp"
    [IO.File]::WriteAllText($Temp, ($Settings | ConvertTo-Json), (New-Object Text.UTF8Encoding $false))
    Move-Item -LiteralPath $Temp -Destination $File -Force
    return $File
}

# ---- the hold (heavy.json) ----
function Read-FletcheryQueueHold {
    # $null when the PC is free. Throws when there is a hold that cannot be read, which keeps it.
    param([Parameter(Mandatory)][string]$LeaseFile)
    for ($Try = 0; ; $Try++) {
        if (-not (Test-Path -LiteralPath $LeaseFile)) { return $null }
        try {
            $Record = [IO.File]::ReadAllText($LeaseFile) | ConvertFrom-Json
            if ($null -eq $Record) { throw 'it is empty' }
            return $Record
        } catch {
            if (-not (Test-Path -LiteralPath $LeaseFile)) { return $null }
            # Its owner may be writing it this moment. Look again briefly before calling it broken.
            if ($Try -ge 5) { throw "Hold file $LeaseFile cannot be read; hold retained." }
            [Threading.Thread]::Sleep(60)
        }
    }
}

function Test-FletcheryQueueHoldAlive {
    # Does the process that took this hold still run? $true whenever that cannot be told.
    param([Parameter(Mandatory)]$Record)
    $Id = 0
    if (-not [int]::TryParse([string](Get-Field $Record 'pid'), [ref]$Id) -or $Id -le 0) { return $true }
    $Process = Get-Process -Id $Id -ErrorAction SilentlyContinue
    if (-not $Process) { return $false }
    # A recycled process ID belongs to another process: compare the start times. PowerShell 7 reads the ISO text back
    # as a DateTime and 5.1 as a string, so compare instants.
    try { $Started = $Process.StartTime.ToUniversalTime() } catch { return $true }
    $Recorded = Get-Field $Record 'processStartUtc'
    if ($Recorded -isnot [datetime]) {
        try { $Recorded = [datetime]::Parse([string]$Recorded, [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::RoundtripKind) }
        catch { return $true }
    }
    return ([math]::Abs(($Started - $Recorded.ToUniversalTime()).TotalSeconds) -lt 1)
}

function Get-FletcheryQueueHolderText {
    param([Parameter(Mandatory)]$Record)
    if ((Get-Field $Record 'owner') -eq 'local') {
        $Project = [string](Get-Field $Record 'project')
        $For = if ($Project) { " for $Project" } else { '' }
        return "local run $(Get-Field $Record 'purpose')$For (pid $(Get-Field $Record 'pid'), $(Get-Field $Record 'user') on $(Get-Field $Record 'host'), since $(Get-Field $Record 'acquiredUtc'))"
    }
    return "CI run $(Get-Field $Record 'runId') attempt $(Get-Field $Record 'attempt') (since $(Get-Field $Record 'acquiredUtc'))"
}

function Get-WorkspacePaths([string[]]$Workspace) {
    $Paths = @($Workspace | Where-Object { $_ })
    if (-not $Paths.Count) { throw 'At least one absolute workspace is required.' }
    $Out = @($Paths | ForEach-Object {
        if (-not [IO.Path]::IsPathRooted($_)) { throw 'Workspace must be absolute.' }
        [IO.Path]::GetFullPath($_).TrimEnd('\')
    } | Select-Object -Unique)
    return , $Out
}

function Write-NewHold([string]$LeaseFile, [hashtable]$Record) {
    # CreateNew is atomic. A partial file after a crash remains a hold, never an invitation to retry.
    [void][IO.Directory]::CreateDirectory((Split-Path -Parent $LeaseFile))
    $Stream = [IO.File]::Open($LeaseFile, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
    try {
        $Bytes = [Text.Encoding]::UTF8.GetBytes(($Record | ConvertTo-Json -Compress -Depth 4))
        $Stream.Write($Bytes, 0, $Bytes.Length); $Stream.Flush($true)
    } finally { $Stream.Dispose() }
}

function Remove-HoldFile([string]$LeaseFile) {
    # Another program may be reading the file at this moment, so a refused delete is tried again for two seconds.
    for ($Try = 0; ; $Try++) {
        try { [IO.File]::Delete($LeaseFile); return }
        catch { if ($Try -ge 20) { throw }; [Threading.Thread]::Sleep(100) }
    }
}

function Assert-FletcheryQueueWorkspacesFree {
    # Throws when a process still names one of these folders, or a file in its Binaries folder is locked.
    param([Parameter(Mandatory)][AllowEmptyCollection()][AllowNull()][string[]]$Workspace)
    $Roots = @($Workspace | Where-Object { $_ })
    if (-not $Roots.Count) { throw 'The hold names no workspace to check; hold retained.' }
    $Processes = @(Get-CimInstance Win32_Process -ErrorAction Stop)
    $Parent = @{}; foreach ($P in $Processes) { $Parent[[int]$P.ProcessId] = [int]$P.ParentProcessId }
    $Protected = New-Object 'Collections.Generic.HashSet[int]'; $Walk = $PID
    while ($Walk -gt 0 -and $Parent.ContainsKey($Walk) -and $Protected.Add($Walk)) { $Walk = $Parent[$Walk] }
    foreach ($P in $Processes) {
        if ($Protected.Contains([int]$P.ProcessId)) { continue }
        $Cmd = [string]$P.CommandLine; $Exe = [string]$P.ExecutablePath
        if ($P.Name -match '^(UnrealEditor|UnrealBuildTool|ShaderCompileWorker)' -and (-not $Cmd -or -not $Exe)) { throw "Cannot inspect $($P.Name) PID $($P.ProcessId); hold retained." }
        foreach ($Root in $Roots) {
            $Key = ($Root -replace '/', '\').TrimEnd('\') + '\'
            if (($Cmd -replace '/', '\').IndexOf($Key, [StringComparison]::OrdinalIgnoreCase) -ge 0 -or ($Exe -replace '/', '\').IndexOf($Key, [StringComparison]::OrdinalIgnoreCase) -ge 0) { throw "Workspace process PID $($P.ProcessId) remains; hold retained." }
        }
    }
    foreach ($Root in $Roots) {
        $Binaries = Join-Path $Root 'Binaries'
        if (-not (Test-Path -LiteralPath $Binaries)) { continue }
        foreach ($File in @(Get-ChildItem -LiteralPath $Binaries -Recurse -File -ErrorAction Stop)) {
            try { $Probe = [IO.File]::Open($File.FullName, 'Open', 'Read', 'None'); $Probe.Dispose() }
            catch { throw "Cannot verify $($File.FullName); hold retained: $($_.Exception.Message)" }
        }
    }
}

function Test-JobObjectGone([string]$Name) {
    # $true only when Windows says that no object has this name. Every other answer, "access denied" too, means it may
    # still be there. The name is a Global one, so every session, also a service's, looks in the same place.
    if (-not ('FletcheryQueueLook' -as [type])) {
        Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class FletcheryQueueLook {
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)] static extern IntPtr OpenJobObject(uint access, bool inherit, string name);
    [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr handle);
    public static int Error(string name) { // 0 when it is there
        IntPtr job = OpenJobObject(0x4, false, name); // JOB_OBJECT_QUERY
        if (job == IntPtr.Zero) { int error = Marshal.GetLastWin32Error(); return error == 0 ? -1 : error; }
        CloseHandle(job);
        return 0;
    }
}
'@
    }
    return ([FletcheryQueueLook]::Error($Name) -eq 2)      # ERROR_FILE_NOT_FOUND
}

function Get-BoundJob($Record) {
    # The job object of a hold that `run` took on this machine, or '' for any other hold: that one keeps the strict rule.
    $Name = Get-Field $Record 'bound'
    if ($Name -is [string] -and $Name -cmatch $script:BoundName -and (Get-Field $Record 'host') -eq [Environment]::MachineName) { return $Name }
    return ''
}

function Assert-BoundJobGone([string]$Name) {
    if (-not (Test-JobObjectGone $Name)) { throw 'The run is gone, but the Windows job object with its program may still be there; hold retained.' }
}

function Clear-FletcheryQueueStaleHold {
    # Removes the hold only when a local run took it, that process is gone, and so is its work: its job object (a hold
    # with "bound"), or everything in its folders (any other). Returns a line that says so, or nothing when there was
    # nothing to remove. Throws when the hold must stay.
    param([Parameter(Mandatory)][string]$LeaseFile)
    $Record = Read-FletcheryQueueHold -LeaseFile $LeaseFile
    if (-not $Record -or (Get-Field $Record 'owner') -ne 'local' -or (Test-FletcheryQueueHoldAlive $Record)) { return }
    $Bound = Get-BoundJob $Record
    if ($Bound) {
        # Windows ends the programs in the job object when it goes. Give the last of them a moment, and look again below.
        Assert-BoundJobGone $Bound
        [Threading.Thread]::Sleep($script:SettleMilliseconds)
    } else { Assert-FletcheryQueueWorkspacesFree -Workspace @(Get-Field $Record 'workspaces') }
    # One reclaimer at a time: without this, a slow one could remove the hold a quick one has just made way for.
    $Guard = $null
    try { $Guard = New-Object IO.FileStream ("$LeaseFile.reclaim"), ([IO.FileMode]::OpenOrCreate), ([IO.FileAccess]::ReadWrite), ([IO.FileShare]::None), 1, ([IO.FileOptions]::DeleteOnClose) }
    catch { return }   # someone else is clearing it now; the caller looks again
    try {
        $Again = Read-FletcheryQueueHold -LeaseFile $LeaseFile
        if (-not $Again -or [string](Get-Field $Again 'token') -ne [string](Get-Field $Record 'token')) { return }
        if ($Bound) { if (Test-FletcheryQueueHoldAlive $Again) { return }; Assert-BoundJobGone $Bound }
        Remove-HoldFile $LeaseFile
    } finally { $Guard.Dispose() }
    return "Reclaimed a stale hold: $(Get-FletcheryQueueHolderText $Record) is no longer running and $(if ($Bound) { 'Windows ended everything it started' } else { 'its workspace is clear' })."
}

function New-FletcheryQueueHold {
    # Takes the PC now for a local run, or throws ("HELD: <who>" when someone has it). Does not look at the line: use
    # Enter-FletcheryQueue for that. -ProcessId is the process whose life is the hold's life. -Bound: see
    # Enter-FletcheryQueue.
    param([Parameter(Mandatory)][string]$LeaseFile, [Parameter(Mandatory)][string[]]$Workspace, [string]$Purpose = 'a local run',
          [string]$Project = '', [int]$ProcessId = $PID, [string]$Bound = '')
    $Paths = Get-WorkspacePaths $Workspace
    if ($Bound -and ($ProcessId -ne $PID -or $Bound -cnotmatch $script:BoundName -or (Test-JobObjectGone $Bound))) { throw '-Bound needs the job object that this process has just made for its program.' }
    $Owner = Get-Process -Id $ProcessId
    $Token = [guid]::NewGuid().ToString('N')
    $Record = @{ schemaVersion = 1; owner = 'local'; runId = 'local'; attempt = '0'; token = $Token; pid = $ProcessId
        processStartUtc = $Owner.StartTime.ToUniversalTime().ToString('o'); host = [Environment]::MachineName; user = [Environment]::UserName
        purpose = $Purpose; workspaces = $Paths; acquiredUtc = [datetime]::UtcNow.ToString('o') }
    if ($Project) { $Record.project = $Project }
    if ($Bound) { $Record.bound = $Bound }
    $Notes = @()
    for ($Try = 0; $Try -lt 3; $Try++) {
        try { Write-NewHold $LeaseFile $Record; return [pscustomobject]@{ Token = $Token; Notes = $Notes } }
        catch [IO.IOException] { if (-not (Test-Path -LiteralPath $LeaseFile)) { throw } }
        $Held = Read-FletcheryQueueHold -LeaseFile $LeaseFile
        if (-not $Held) { continue }
        if ((Get-Field $Held 'owner') -eq 'local' -and -not (Test-FletcheryQueueHoldAlive $Held)) {
            $Notes += @(Clear-FletcheryQueueStaleHold -LeaseFile $LeaseFile)
            continue
        }
        throw "HELD: $(Get-FletcheryQueueHolderText $Held)"
    }
    throw 'HELD: the hold changed while it was being taken; try again.'
}

function Remove-FletcheryQueueHold {
    # Gives the PC back. $true when this token's hold was removed; $false when it is gone or someone else's.
    param([Parameter(Mandatory)][string]$LeaseFile, [Parameter(Mandatory)][string]$Token)
    $Held = Read-FletcheryQueueHold -LeaseFile $LeaseFile
    if (-not $Held -or [string](Get-Field $Held 'token') -cne $Token) { return $false }
    Remove-HoldFile $LeaseFile
    return $true
}

# ---- a CI run's hold: named by run ID and attempt, not by a process, so it outlives a step ----
function Assert-RunNumber([string]$RunId, [string]$Attempt) {
    if ($RunId -notmatch '^\d+$' -or $Attempt -notmatch '^\d+$') { throw 'A numeric run ID and attempt are required.' }
}

function Assert-FletcheryQueueRun {
    # Throws unless this run holds the PC and its folders are clear.
    param([Parameter(Mandatory)][string]$LeaseFile, [Parameter(Mandatory)][AllowEmptyString()][string]$RunId, [Parameter(Mandatory)][AllowEmptyString()][string]$Attempt)
    Assert-RunNumber $RunId $Attempt
    $Record = Read-FletcheryQueueHold -LeaseFile $LeaseFile
    if (-not $Record -or [string](Get-Field $Record 'schemaVersion') -ne '1' -or [string](Get-Field $Record 'runId') -ne $RunId -or
        [string](Get-Field $Record 'attempt') -ne $Attempt -or -not @(Get-Field $Record 'workspaces' | Where-Object { $_ }).Count) { throw 'Lease owner does not match; hold retained.' }
    Assert-FletcheryQueueWorkspacesFree -Workspace @(Get-Field $Record 'workspaces')
}

function Enter-FletcheryQueueRun {
    # Takes the PC for a CI run. Waits for a live local run; another CI run's hold is an error, not a wait.
    param([Parameter(Mandatory)][string]$LeaseFile, [Parameter(Mandatory)][AllowEmptyString()][string]$RunId, [Parameter(Mandatory)][AllowEmptyString()][string]$Attempt,
          [Parameter(Mandatory)][string[]]$Workspace, [string]$Project = '', [double]$WaitMinutes = 480, [double]$PollSeconds = 30)
    Assert-RunNumber $RunId $Attempt
    $Record = @{ schemaVersion = 1; runId = $RunId; attempt = $Attempt; workspaces = (Get-WorkspacePaths $Workspace); acquiredUtc = [datetime]::UtcNow.ToString('o') }
    if ($Project) { $Record.project = $Project }
    $Deadline = [datetime]::UtcNow.AddMinutes($WaitMinutes)
    while ($true) {
        try { Write-NewHold $LeaseFile $Record; break }
        catch [IO.IOException] { if (-not (Test-Path -LiteralPath $LeaseFile)) { throw } }
        $Held = Read-FletcheryQueueHold -LeaseFile $LeaseFile
        if (-not $Held) { continue }
        if ((Get-Field $Held 'owner') -ne 'local') { throw "The PC is held by $(Get-FletcheryQueueHolderText $Held); hold retained." }
        if (-not (Test-FletcheryQueueHoldAlive $Held)) { Clear-FletcheryQueueStaleHold -LeaseFile $LeaseFile; continue }
        if ([datetime]::UtcNow -ge $Deadline) { throw "Gave up after $WaitMinutes min waiting for $(Get-FletcheryQueueHolderText $Held)." }
        Write-Output "Waiting for $(Get-FletcheryQueueHolderText $Held)."
        Start-Sleep -Milliseconds ([int][Math]::Max(50, $PollSeconds * 1000))
    }
    # Something from before may still run there. A failure here deliberately leaves the new hold for someone to look at.
    Assert-FletcheryQueueRun -LeaseFile $LeaseFile -RunId $RunId -Attempt $Attempt
}

function Exit-FletcheryQueueRun {
    param([Parameter(Mandatory)][string]$LeaseFile, [Parameter(Mandatory)][AllowEmptyString()][string]$RunId, [Parameter(Mandatory)][AllowEmptyString()][string]$Attempt)
    Assert-FletcheryQueueRun -LeaseFile $LeaseFile -RunId $RunId -Attempt $Attempt
    $Again = Read-FletcheryQueueHold -LeaseFile $LeaseFile
    if (-not $Again -or [string](Get-Field $Again 'runId') -ne $RunId -or [string](Get-Field $Again 'attempt') -ne $Attempt) { throw 'Lease changed; hold retained.' }
    Remove-HoldFile $LeaseFile
}

# ---- the line (heavy.queue and the priority marker) ----
function Get-FletcheryQueuePriority {
    # Why priority work has this machine next, or $null. Only a fresh marker counts, so a stopped program that left one
    # behind never blocks the PC for long.
    param([Parameter(Mandatory)]$Paths)
    $Item = Get-Item -LiteralPath $Paths.Priority -ErrorAction SilentlyContinue
    if (-not $Item -or ([datetime]::UtcNow - $Item.LastWriteTimeUtc).TotalMinutes -ge $script:FreshMinutes) { return $null }
    $Why = ''
    try { $Why = [string](Get-Field ([IO.File]::ReadAllText($Paths.Priority) | ConvertFrom-Json) 'why') } catch { $Why = '' }
    if ($Why) { return "priority work ($Why)" }
    return 'priority work waiting for this machine'
}

function Get-FletcheryQueueTickets {
    # The fresh tickets, in turn order. Throws when the line is there but cannot be read.
    param([Parameter(Mandatory)]$Paths)
    if (-not (Test-Path -LiteralPath $Paths.Tickets)) { return }
    $Now = [datetime]::UtcNow
    foreach ($File in @(Get-ChildItem -LiteralPath $Paths.Tickets -Filter '*.json' -File -ErrorAction Stop | Sort-Object Name)) {
        if ($File.Name -notmatch $script:TicketName) { continue }
        $Age = ($Now - $File.LastWriteTimeUtc).TotalMinutes
        if ($Age -ge $script:FreshMinutes) {
            if ($Age -ge 60) { Remove-Item -LiteralPath $File.FullName -Force -ErrorAction SilentlyContinue }
            continue
        }
        $Purpose = 'another run'; $Project = ''; $Since = ''
        try {
            $Record = [IO.File]::ReadAllText($File.FullName) | ConvertFrom-Json
            if (Get-Field $Record 'purpose') { $Purpose = [string](Get-Field $Record 'purpose') }
            $Project = [string](Get-Field $Record 'project'); $Since = [string](Get-Field $Record 'queuedUtc')
        } catch { $Purpose = 'another run' }
        [pscustomobject]@{ Name = $File.Name; Path = $File.FullName; Purpose = $Purpose; Project = $Project; Since = $Since; Rank = [int]$File.Name.Substring(0, 1) }
    }
}

function New-FletcheryQueueTicket {
    # Takes a place in the line. Returns the ticket's path, or $null when it could not be written (the run then waits
    # behind everyone who has one).
    param([Parameter(Mandatory)]$Paths, [string]$Purpose, [string]$Project = '', [ValidateRange(0, 9)][int]$Rank = 2)
    try {
        [void][IO.Directory]::CreateDirectory($Paths.Tickets)
        $Name = '{0}-{1}-{2}.json' -f $Rank, [datetime]::UtcNow.ToString('yyyyMMddTHHmmssfffffffZ'), [guid]::NewGuid().ToString('N').Substring(0, 8)
        $Path = Join-Path $Paths.Tickets $Name
        $Record = @{ purpose = "local run $Purpose"; pid = $PID; host = [Environment]::MachineName; user = [Environment]::UserName; queuedUtc = [datetime]::UtcNow.ToString('o') }
        if ($Project) { $Record.project = $Project }
        [IO.File]::WriteAllText($Path, ($Record | ConvertTo-Json -Compress), (New-Object Text.UTF8Encoding $false))
        return $Path
    } catch { return $null }
}

function Remove-FletcheryQueueTicket {
    param([string]$Ticket)
    if ($Ticket) { Remove-Item -LiteralPath $Ticket -Force -ErrorAction SilentlyContinue }
}

function Get-FletcheryQueueAhead {
    # Who is in front of this ticket, which this also keeps fresh. Without a ticket, everyone in the line is.
    param([Parameter(Mandatory)]$Paths, [string]$Ticket)
    if ($Ticket) { try { [IO.File]::SetLastWriteTimeUtc($Ticket, [datetime]::UtcNow) } catch { $null = $_ } }
    $Mine = if ($Ticket) { Split-Path -Leaf $Ticket } else { '' }
    Get-FletcheryQueueTickets $Paths | Where-Object { -not $Mine -or [string]::CompareOrdinal($_.Name, $Mine) -lt 0 }
}

function Get-FletcheryQueuePlace {
    # A run's place in the line, in words, from who is ahead of it (Get-FletcheryQueueAhead).
    param([object[]]$Ahead = @())
    $Names = @($Ahead | Where-Object { $_ } | ForEach-Object { [string]$_.Purpose })
    if (-not $Names.Count) { return 'First in line.' }
    $More = if ($Names.Count -gt 3) { "; and $($Names.Count - 3) more" } else { '' }
    return "Place $($Names.Count + 1) in line, after: $(@($Names | Select-Object -First 3) -join '; ')$More."
}

function Get-FletcheryQueueWaitMinutes {
    # How long a run waits for its turn when nobody says. 0 refuses at once.
    $Value = 0.0; $Text = Get-FletcheryQueueSetting WAIT_MINUTES
    if ($Text -and [double]::TryParse($Text, [Globalization.NumberStyles]::Float, [Globalization.CultureInfo]::InvariantCulture, [ref]$Value)) { return [Math]::Max(0.0, $Value) }
    return $script:DefaultWaitMinutes
}

# ---- taking turns ----
function Enter-FletcheryQueue {
    # Waits for this run's turn and takes the PC. Returns the hold; pass it to Exit-FletcheryQueue in a finally block.
    #
    #   Owned = $true    this run has the PC.
    #   Owned = $false   a run that started this one has it (Nested), or -Force ran on without it (Why says who has it).
    #
    # When the turn does not come within -WaitMinutes it throws, with the error ID FletcheryQueueBusy, or
    # FletcheryQueueUnavailable when the queue itself could not be used. In both cases nothing may start.
    #
    # -Force does not wait and runs on without the PC when it is taken. That is a person's decision, never a default.
    # -SkipLine is for a step of a job that already waited its turn. -AheadOf and -Pause replace how this looks at the
    # line and how it waits, for a program that keeps its own ticket or must be able to stop waiting.
    #
    # -Bound is for `fletchery-queue.ps1 run` alone: the job object that ends its program together with this process. Do
    # not pass it from anywhere else. Work outside that object would then run on while the next job starts.
    param([string]$Purpose = 'a local run', [string]$Project = '', [string[]]$Workspace = @(), [double]$WaitMinutes = -1, [double]$PollSeconds = 15,
          [ValidateRange(0, 9)][int]$Rank = 2, [switch]$Force, [switch]$SkipLine, $Paths, [int]$ProcessId = $PID, [scriptblock]$AheadOf, [scriptblock]$Pause,
          [string]$Bound = '')
    if (-not $Paths) { $Paths = Get-FletcheryQueuePaths }
    $Label = Get-FletcheryQueueSetting PURPOSE
    if ($Label -and $Purpose -notlike "$([Management.Automation.WildcardPattern]::Escape($Label))*") { $Purpose = "${Label}: $Purpose" }
    if (-not $Project) { $Project = Get-FletcheryQueueSetting PROJECT }
    if ($WaitMinutes -lt 0) { $WaitMinutes = Get-FletcheryQueueWaitMinutes }
    if (-not $AheadOf) { $AheadOf = { param($Ticket) Get-FletcheryQueueAhead -Paths $Paths -Ticket $Ticket } }
    if (-not $Pause) { $Pause = { param($Milliseconds) Start-Sleep -Milliseconds $Milliseconds } }
    $Hold = [pscustomobject]@{ Owned = $false; Nested = $false; File = $Paths.LeaseFile; Token = $null; Purpose = $Purpose; Project = $Project; Why = ''; Before = $null }

    $Parents = @([Environment]::GetEnvironmentVariable('FLETCHERY_QUEUE_HOLD'), [Environment]::GetEnvironmentVariable($script:Alias.HOLD)) | Where-Object { $_ }
    if ($Parents) {
        $Current = $null
        try { $Current = Read-FletcheryQueueHold -LeaseFile $Paths.LeaseFile } catch { $Current = $null }
        if ($Current -and [string](Get-Field $Current 'token') -cin @($Parents)) {
            Write-Host "Running under the parent run's hold on the PC ($(Get-Field $Current 'purpose'))."
            $Hold.Nested = $true
            return $Hold
        }
    }

    $Deadline = [datetime]::UtcNow.AddMinutes($WaitMinutes)
    $Began = [datetime]::UtcNow; $SaidAt = $Began
    $Taken = $null; $Ticket = $null; $Said = ''; $Why = ''; $Busy = $false
    try {
        while ($true) {
            try {
                if (-not $SkipLine) {
                    $Priority = Get-FletcheryQueuePriority $Paths
                    if ($Priority -and $Rank -gt 0) { throw "HELD: $Priority" }
                    if (-not $Force) {
                        $Ahead = @(& $AheadOf $Ticket)
                        if ($Ahead.Count) { throw "HELD: $($Ahead[0].Purpose), which is first of $($Ahead.Count) queued ahead of this run" }
                    }
                }
                $Taken = New-FletcheryQueueHold -LeaseFile $Paths.LeaseFile -Workspace $Workspace -Purpose $Purpose -Project $Project -ProcessId $ProcessId -Bound $Bound
                break
            } catch {
                $Busy = $_.Exception.Message -like 'HELD:*'
                $Why = ([string]$_.Exception.Message) -replace '^HELD:\s*', ''
                if ($Force -or [datetime]::UtcNow -ge $Deadline) { break }
            }
            $Line = ''
            if (-not $SkipLine) {
                # A ticket that is gone (the PC slept, someone cleaned up) is taken anew: without one a run is always last.
                if (-not $Ticket -or -not (Test-Path -LiteralPath $Ticket)) { $Ticket = New-FletcheryQueueTicket -Paths $Paths -Purpose $Purpose -Project $Project -Rank $Rank }
                # This also keeps the ticket fresh while priority work is waited for.
                try { $Line = ' ' + (Get-FletcheryQueuePlace @(& $AheadOf $Ticket)) } catch { $Line = '' }
            }
            $Now = [datetime]::UtcNow
            if ("$Why$Line" -ne $Said) { Write-Host "Queued for this machine (waits up to $WaitMinutes min; do not start it again): it is in use by $Why.$Line"; $Said = "$Why$Line"; $SaidAt = $Now }
            elseif (($Now - $SaidAt).TotalMinutes -ge $script:ReportMinutes) { Write-Host "Still queued after $([int][Math]::Floor(($Now - $Began).TotalMinutes)) of up to $WaitMinutes min: the machine is in use by $Why.$Line"; $SaidAt = $Now }
            & $Pause ([int][Math]::Max(1, $PollSeconds * 1000))
        }
    } finally { Remove-FletcheryQueueTicket $Ticket }

    if (-not $Taken) {
        $Hold.Why = $Why
        if ($Force) { return $Hold }
        if ($Busy) { throw (New-QueueError "The PC is in use by $Why, so $Purpose was not started. Nothing ran: do not read this as a pass or a failure." 'FletcheryQueueBusy' $Why) }
        throw (New-QueueError "The Fletchery queue could not be used for ${Purpose}, so it was not started: $Why" 'FletcheryQueueUnavailable' $Why)
    }
    $Taken.Notes | ForEach-Object { Write-Host $_ }
    $Hold.Token = $Taken.Token
    $Hold.Owned = $true
    # What this run starts is part of it. The token goes under both names, because a child may use an older script. The
    # file's path goes under the older name only, which old and new code both read: a child that sets that name itself (a
    # test on a temporary queue) then replaces it instead of contradicting it.
    $Hold.Before = @{ LeaseWas = [Environment]::GetEnvironmentVariable($script:Alias.LEASE) }
    $env:FLETCHERY_QUEUE_HOLD = $Hold.Token
    [Environment]::SetEnvironmentVariable($script:Alias.HOLD, $Hold.Token)
    [Environment]::SetEnvironmentVariable($script:Alias.LEASE, $Paths.LeaseFile)
    Write-Host "Holding the PC for $Purpose; build jobs wait until it finishes."
    return $Hold
}

function Exit-FletcheryQueue {
    # Gives the PC back, if this run is the one that took it.
    param($Hold)
    if (-not $Hold -or -not $Hold.Owned) { return }
    try { $null = Remove-FletcheryQueueHold -LeaseFile $Hold.File -Token $Hold.Token }
    catch { Write-Host "WARNING: could not release the PC hold for $($Hold.Purpose): $($_.Exception.Message)" }
    foreach ($Name in 'FLETCHERY_QUEUE_HOLD', $script:Alias.HOLD) {
        if ([Environment]::GetEnvironmentVariable($Name) -ceq $Hold.Token) { [Environment]::SetEnvironmentVariable($Name, $null) }
    }
    if ($Hold.Before -and [Environment]::GetEnvironmentVariable($script:Alias.LEASE) -eq $Hold.File) {
        [Environment]::SetEnvironmentVariable($script:Alias.LEASE, $Hold.Before.LeaseWas)
    }
    $Hold.Owned = $false
}

# ---- watching a run ----
function Get-FletcheryQueueProcessTree {
    # The launched process and every process it started, followed by parent ID. Never matched by name.
    param([Parameter(Mandatory)][int]$ProcessId)
    $All = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Select-Object ProcessId, ParentProcessId)
    $Tree = New-Object System.Collections.Generic.List[int]
    $Tree.Add($ProcessId)
    for ($i = 0; $i -lt $Tree.Count; $i++) {
        foreach ($Candidate in $All) {
            if ($Candidate.ParentProcessId -eq $Tree[$i] -and -not $Tree.Contains([int]$Candidate.ProcessId)) { $Tree.Add([int]$Candidate.ProcessId) }
        }
    }
    return , $Tree.ToArray()
}

function Wait-FletcheryQueue {
    # Waits for a process this run started. When -Progress has answered $false for -StallMinutes, stops that process
    # and everything it started, runs -OnStalled, releases -Hold, prints a FAIL line and returns $true. Returns $false
    # when the process ends by itself. -Progress is called about every -IntervalSeconds and answers $true when the run
    # has moved on since the last call.
    param([Parameter(Mandatory)][System.Diagnostics.Process]$Process, $Hold, [Parameter(Mandatory)][scriptblock]$Progress,
          [double]$StallMinutes = 25, [double]$IntervalSeconds = 60, [datetime]$Since = (Get-Date), [scriptblock]$OnStalled)
    while (-not $Process.WaitForExit([int]($IntervalSeconds * 1000))) {
        if (& $Progress) { $Since = Get-Date }
        $Idle = ((Get-Date) - $Since).TotalMinutes
        if ($Idle -lt $StallMinutes) { continue }
        $Mins = [int][Math]::Floor($Idle)
        $Tree = Get-FletcheryQueueProcessTree -ProcessId $Process.Id
        # A crash reporter that watches one of these (-MONITOR=<pid>) goes first: an editor killed with its reporter
        # still attached can become a process nothing can end. Children before parents, for the same reason.
        $Watchers = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
            $Line = $_.CommandLine
            $Line -and @($Tree | Where-Object { $Line -match "-MONITOR=$_(\D|$)" }).Count -gt 0
        } | ForEach-Object { [int]$_.ProcessId })
        foreach ($Id in $Watchers) { Stop-Process -Id $Id -Force -ErrorAction SilentlyContinue }
        for ($i = $Tree.Count - 1; $i -ge 0; $i--) { Stop-Process -Id $Tree[$i] -Force -ErrorAction SilentlyContinue }
        Write-Host "Stopped the stalled run (pid $($Process.Id), $($Tree.Count) process(es) in its tree)."
        if ($OnStalled) { & $OnStalled }
        Exit-FletcheryQueue $Hold
        Write-Host "RESULT: FAIL (stalled: no log output for $Mins min)"
        return $true
    }
    return $false
}

# ---- looking, and choosing a copy ----
function Get-FletcheryQueueStatus {
    # Who has the PC and who waits. Changes nothing.
    param($Paths)
    if (-not $Paths) { $Paths = Get-FletcheryQueuePaths }
    $Holder = $null; $Alive = $null; $Record = $null
    try {
        $Record = Read-FletcheryQueueHold -LeaseFile $Paths.LeaseFile
        if ($Record) {
            $Holder = Get-FletcheryQueueHolderText $Record
            if ((Get-Field $Record 'owner') -eq 'local') { $Alive = Test-FletcheryQueueHoldAlive $Record }
        }
    } catch { $Holder = 'an unreadable hold (kept as a hold)' }
    return [pscustomobject]@{
        machine = [Environment]::MachineName; folder = $Paths.Folder; source = $Paths.Source; lease = $Paths.LeaseFile
        free = ($null -eq $Holder); holder = $Holder; project = [string](Get-Field $Record 'project'); purpose = [string](Get-Field $Record 'purpose')
        holderAlive = $Alive; priority = (Get-FletcheryQueuePriority $Paths)
        waiting = @(Get-FletcheryQueueTickets $Paths | ForEach-Object { [pscustomobject]@{ rank = $_.Rank; project = $_.Project; purpose = $_.Purpose; since = $_.Since; ticket = $_.Name } })
    }
}

function Get-ModuleFileVersion([string]$File) {
    try { $First = [string](Get-Content -LiteralPath $File -TotalCount 1 -ErrorAction Stop) } catch { return $null }
    if ($First -match '^# FletcheryQueue-Version: (\d+)\.(\d+)\.(\d+)\s*$') { return [version]"$($Matches[1]).$($Matches[2]).$($Matches[3])" }
    return $null
}

function Find-FletcheryQueueModule {
    # For a project that carries its own copy of this file: the installed Fletchery's copy, when it is newer and has the
    # same major version (the same file format); else ''. FLETCHERY_QUEUE_MODULE names another copy, or "own" for this one.
    $Named = [string]$env:FLETCHERY_QUEUE_MODULE
    if ($Named -eq 'own') { return '' }
    $Mine = Get-ModuleFileVersion $PSCommandPath
    if ($Named) {
        $Version = Get-ModuleFileVersion $Named
        if (-not $Version -or $Version.Major -ne $Mine.Major) { throw (New-QueueError "FLETCHERY_QUEUE_MODULE names $Named, which is not a usable copy of the Fletchery queue. Nothing starts." 'FletcheryQueueConflict') }
        return $Named
    }
    if (-not $env:LOCALAPPDATA) { return '' }
    $Installed = Join-Path $env:LOCALAPPDATA 'Programs\Fletchery\fletchery\FletcheryQueue.psm1'
    $Version = Get-ModuleFileVersion $Installed
    if ($Version -and $Version.Major -eq $Mine.Major -and $Version -gt $Mine) { return $Installed }
    return ''
}

Export-ModuleMember -Function *-FletcheryQueue*
