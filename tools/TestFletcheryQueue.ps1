# Checks the Fletchery queue (fletchery/FletcheryQueue.psm1 and fletchery-queue.ps1) with real processes on a temporary
# folder. It never looks at this machine's own queue: ProgramData and every queue variable are replaced first.
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools/TestFletcheryQueue.ps1
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$Root = Join-Path ([IO.Path]::GetTempPath()) ('FletcheryQueue-' + [guid]::NewGuid().ToString('N'))
[void][IO.Directory]::CreateDirectory($Root)
$Source = Join-Path (Split-Path -Parent $PSScriptRoot) 'fletchery'
$Cli = Join-Path $Source 'fletchery-queue.ps1'
$Shell = (Get-Process -Id $PID).Path
$Saved = @{}
foreach ($Item in @(Get-ChildItem Env: | Where-Object { $_.Name -match '^(FLETCHERY_QUEUE_|LS_)' -or $_.Name -in 'ProgramData', 'LOCALAPPDATA' })) { $Saved[$Item.Name] = $Item.Value }
function Clear-QueueEnv { Get-ChildItem Env: | Where-Object { $_.Name -match '^(FLETCHERY_QUEUE_|LS_)' } | ForEach-Object { Remove-Item "Env:$($_.Name)" } }
Clear-QueueEnv
$env:ProgramData = Join-Path $Root 'ProgramData'
$env:LOCALAPPDATA = Join-Path $Root 'LocalAppData'
Import-Module (Join-Path $Source 'FletcheryQueue.psm1') -Force -DisableNameChecking

function global:Get-CimInstance {
    # Real processes, without another account's Unreal: reclaiming rightly refuses while one of those cannot be inspected.
    CimCmdlets\Get-CimInstance @args | Where-Object { $_.CommandLine -or $_.Name -notmatch '^(UnrealEditor|UnrealBuildTool|ShaderCompileWorker)' }
}

$Started = New-Object Collections.Generic.List[Diagnostics.Process]
$Count = 0
function Assert([bool]$Ok, [string]$Message) { if (-not $Ok) { throw "FAILED: $Message" }; $script:Count++; Write-Host "ok $Message" }
function Get-Failure([scriptblock]$Code) { try { $null = & $Code; return $null } catch { return $_ } }
function New-Folder([string]$Name) { $Path = Join-Path $Root $Name; [void][IO.Directory]::CreateDirectory($Path); return $Path }
function Wait-Until([scriptblock]$Test, [string]$What, [int]$Seconds = 60) {
    $End = [datetime]::UtcNow.AddSeconds($Seconds)
    while (-not (& $Test)) { if ([datetime]::UtcNow -gt $End) { throw "FAILED: timed out waiting for $What" }; Start-Sleep -Milliseconds 100 }
}
function Start-Hidden([string]$File, [string]$Arguments, [string]$Label) {
    $Process = Start-Process $File -ArgumentList $Arguments -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $Root "$Label.out") -RedirectStandardError (Join-Path $Root "$Label.err")
    $null = $Process.Handle
    $Started.Add($Process)
    return $Process
}
function Get-Said([string]$Label) {
    # Read while the process may still write.
    $Text = ''
    foreach ($End in 'out', 'err') {
        $File = Join-Path $Root "$Label.$End"
        if (-not (Test-Path -LiteralPath $File)) { continue }
        $Stream = [IO.File]::Open($File, 'Open', 'Read', 'ReadWrite'); $Reader = New-Object IO.StreamReader $Stream
        try { $Text += $Reader.ReadToEnd() } finally { $Reader.Dispose() }
    }
    return $Text
}

$Worker = Join-Path $Root 'worker.ps1'
@'
param([string]$Module, [string]$Folder, [string]$Name, [string]$Project, [int]$HoldMs, [int]$Rank = 2, [string]$Log, [double]$Wait = 5)
$ErrorActionPreference = 'Stop'
function global:Get-CimInstance {
    # Real processes, without another account's Unreal: reclaiming rightly refuses while one of those cannot be inspected.
    CimCmdlets\Get-CimInstance @args | Where-Object { $_.CommandLine -or $_.Name -notmatch '^(UnrealEditor|UnrealBuildTool|ShaderCompileWorker)' }
}
Import-Module $Module -DisableNameChecking
$Hold = Enter-FletcheryQueue -Paths (Get-FletcheryQueuePaths -Folder $Folder) -Purpose $Name -Project $Project -Workspace (Join-Path $Folder "work-$Name") -Rank $Rank -WaitMinutes $Wait -PollSeconds 0.1
try {
    [IO.File]::WriteAllText((Join-Path $Log "$([datetime]::UtcNow.Ticks)-start-$Name"), '')
    Start-Sleep -Milliseconds $HoldMs
    while (Test-Path -LiteralPath (Join-Path $Log "keep-$Name")) { Start-Sleep -Milliseconds 100 }      # until the test lets it go
    [IO.File]::WriteAllText((Join-Path $Log "$([datetime]::UtcNow.Ticks)-end-$Name"), '')
} finally { Exit-FletcheryQueue $Hold }
'@ | Set-Content -LiteralPath $Worker
function Start-Worker([string]$Folder, [string]$Name, [string]$Log, [int]$HoldMs = 500, [int]$Rank = 2, [string]$Project = 'Harbor') {
    return (Start-Hidden $Shell "-NoProfile -ExecutionPolicy Bypass -File `"$Worker`" -Module `"$(Join-Path $Source 'FletcheryQueue.psm1')`" -Folder `"$Folder`" -Name $Name -Project $Project -HoldMs $HoldMs -Rank $Rank -Log `"$Log`"" $Name)
}
function Get-Order([string]$Log) { return @(Get-ChildItem -LiteralPath $Log | Sort-Object Name | ForEach-Object { $_.Name -replace '^\d+-', '' }) }
function Assert-OneAtATime([string]$Log, [string]$Message) {
    $Order = @(Get-Order $Log); $Fine = $Order.Count -gt 0 -and $Order.Count % 2 -eq 0
    for ($i = 0; $Fine -and $i -lt $Order.Count; $i += 2) { $Fine = $Order[$i] -like 'start-*' -and $Order[$i + 1] -eq ($Order[$i] -replace '^start', 'end') }
    Assert $Fine "$Message ($($Order -join ', '))"
}
function Get-DeadHold([string]$Work) {
    # A hold as a run that crashed leaves it: its process has ended.
    $Dead = Start-Hidden $Shell '-NoProfile -Command exit' "dead-$([guid]::NewGuid().ToString('N').Substring(0,6))"
    $At = $Dead.StartTime.ToUniversalTime().ToString('o'); $Dead.WaitForExit()
    return @{ schemaVersion = 1; owner = 'local'; runId = 'local'; attempt = '0'; token = 'dead'; pid = $Dead.Id; processStartUtc = $At; host = 'x'; user = 'x'; purpose = 'crashed build'; workspaces = @($Work); acquiredUtc = $At }
}
function Write-Json([string]$File, $Record) { [IO.File]::WriteAllText($File, ($Record | ConvertTo-Json -Depth 4)) }

try {
    # ---- where the queue is ----
    $E = Get-Failure { Get-FletcheryQueuePaths }
    Assert ($E -and $E.FullyQualifiedErrorId -like 'FletcheryQueueNotSetUp*') 'a machine nobody set up fails closed'
    Assert ($E.Exception.Message -match 'setup -Folder' -and $E.Exception.Message -match 'setup -New') 'and says how to set it up'
    Assert (-not (Test-Path -LiteralPath $env:ProgramData)) 'looking changes nothing'
    $Old = New-Folder 'old'; $Other = New-Folder 'other'
    Assert ((Get-FletcheryQueuePaths -LegacyFolder $Old).LeaseFile -eq (Join-Path $Old 'heavy.json')) 'a project''s built-in folder is used when there is no setting'
    $Config = Set-FletcheryQueueFolder -Folder $Old
    Assert ((Get-FletcheryQueuePaths).Folder -eq $Old -and $Config -eq (Join-Path $env:ProgramData 'Fletchery\queue.json')) 'queue.json names the folder'
    $E = Get-Failure { Set-FletcheryQueueFolder -Folder $Other }
    Assert ($E -and $E.Exception.Message -match '-Replace') 'setup does not change an existing setting by itself'
    Write-Json (Join-Path $Old 'heavy.json') @{ schemaVersion = 1; runId = '7'; attempt = '1'; workspaces = @($Old) }
    $E = Get-Failure { Set-FletcheryQueueFolder -Folder $Other -Replace }
    Assert ($E -and $E.Exception.Message -match 'in use') 'setup does not move a queue that is in use'
    Remove-Item -LiteralPath (Join-Path $Old 'heavy.json')
    Write-Json $Config @{ schemaVersion = 1; folder = $Old; backgroundThreads = 6 }
    $null = Set-FletcheryQueueFolder -Folder $Other -Replace
    $Kept = [IO.File]::ReadAllText($Config) | ConvertFrom-Json
    Assert ($Kept.folder -eq $Other -and $Kept.backgroundThreads -eq 6) 'setup changes the folder and keeps the other settings'
    $E = Get-Failure { Get-FletcheryQueuePaths -LegacyFolder $Old }
    Assert ($E -and $E.FullyQualifiedErrorId -like 'FletcheryQueueConflict*') 'queue.json against an older built-in folder that still exists fails closed'
    $env:LS_HEAVY_LEASE = Join-Path $Old 'heavy.json'
    Assert ((Get-FletcheryQueuePaths).Folder -eq $Old) 'the older variable still works and comes before queue.json'
    $env:FLETCHERY_QUEUE_LEASE = Join-Path $Other 'heavy.json'
    $E = Get-Failure { Get-FletcheryQueuePaths }
    Assert ($E -and $E.FullyQualifiedErrorId -like 'FletcheryQueueConflict*') 'two variables that disagree fail closed'
    Assert ((Get-FletcheryQueuePaths -Folder $Old).Source -eq 'the caller') 'an explicit folder comes first'
    Clear-QueueEnv
    [IO.File]::WriteAllText($Config, '{ "folder": ')
    $E = Get-Failure { Get-FletcheryQueuePaths -LegacyFolder $Old }
    Assert ($E -and $E.FullyQualifiedErrorId -like 'FletcheryQueueConflict*') 'an unreadable queue.json fails closed'
    [IO.File]::WriteAllText($Config, '{ "folder": "queue" }')
    Assert ([bool](Get-Failure { Get-FletcheryQueuePaths })) 'a relative folder in queue.json fails closed'
    Remove-Item -LiteralPath $Config
    $Real = New-Folder 'real'; $Link = Join-Path $Root 'link'
    $null = New-Item -ItemType Junction -Path $Link -Target $Real
    $env:LS_HEAVY_LEASE = Join-Path $Real 'heavy.json'; $env:FLETCHERY_QUEUE_LEASE = Join-Path $Link 'heavy.json'
    Assert ([bool](Get-FletcheryQueuePaths)) 'two spellings of one folder through a junction agree'
    Clear-QueueEnv
    [IO.Directory]::Delete($Link)

    # ---- how long a run waits ----
    Assert ((Get-FletcheryQueueWaitMinutes) -eq 480) 'a run waits eight hours when nobody says'
    $env:LS_LANE_WAIT_MINUTES = '90'
    Assert ((Get-FletcheryQueueWaitMinutes) -eq 90) 'the older variable still sets it'
    Clear-QueueEnv; $env:FLETCHERY_QUEUE_WAIT_MINUTES = '0'
    Assert ((Get-FletcheryQueueWaitMinutes) -eq 0) 'and 0 refuses at once'
    Clear-QueueEnv

    # ---- one run ----
    $Q = New-Folder 'one'; $Paths = Get-FletcheryQueuePaths -Folder $Q; $Work = Join-Path $Q 'work'
    $Hold = Enter-FletcheryQueue -Paths $Paths -Purpose 'nightly build' -Project 'Harbor' -Workspace $Work -WaitMinutes 0
    $Record = [IO.File]::ReadAllText($Paths.LeaseFile) | ConvertFrom-Json
    Assert ($Hold.Owned -and $Record.schemaVersion -eq 1 -and $Record.owner -eq 'local' -and $Record.pid -eq $PID -and $Record.project -eq 'Harbor' -and $Record.token -eq $Hold.Token) 'the hold names the run and its project'
    Assert ($env:FLETCHERY_QUEUE_HOLD -eq $Hold.Token -and $env:LS_LANE_HOLD -eq $Hold.Token -and $env:LS_HEAVY_LEASE -eq $Paths.LeaseFile) 'children get the hold under both names'
    $Inner = Enter-FletcheryQueue -Paths $Paths -Purpose 'its tests' -Workspace $Work -WaitMinutes 0
    Assert ($Inner.Nested -and -not $Inner.Owned) 'a nested run uses its parent''s hold'
    Exit-FletcheryQueue $Inner
    Assert (Test-Path -LiteralPath $Paths.LeaseFile) 'and does not release it'
    Assert (-not (Remove-FletcheryQueueHold -LeaseFile $Paths.LeaseFile -Token 'wrong') -and (Test-Path -LiteralPath $Paths.LeaseFile)) 'a wrong token releases nothing'
    $Token = $env:FLETCHERY_QUEUE_HOLD; Remove-Item Env:FLETCHERY_QUEUE_HOLD, Env:LS_LANE_HOLD
    $E = Get-Failure { Enter-FletcheryQueue -Paths $Paths -Purpose 'second' -Workspace $Work -WaitMinutes 0 }
    Assert ($E -and $E.FullyQualifiedErrorId -like 'FletcheryQueueBusy*' -and $E.Exception.Message -match 'nightly build for Harbor') 'a second run is refused and hears who has the PC'
    $Forced = Enter-FletcheryQueue -Paths $Paths -Purpose 'second' -Workspace $Work -Force
    Assert (-not $Forced.Owned -and $Forced.Why -match 'nightly build') 'a forced run goes on without taking the hold'
    $env:FLETCHERY_QUEUE_HOLD = $Token
    Exit-FletcheryQueue $Hold
    Assert (-not (Test-Path -LiteralPath $Paths.LeaseFile) -and -not $env:FLETCHERY_QUEUE_HOLD -and -not $env:LS_HEAVY_LEASE) 'the end of the run frees the PC and its variables'

    # ---- fail closed ----
    [IO.File]::WriteAllText($Paths.LeaseFile, '{ "owner": "loc')
    $E = Get-Failure { Enter-FletcheryQueue -Paths $Paths -Purpose 'x' -Workspace $Work -WaitMinutes 0 }
    Assert ($E -and $E.FullyQualifiedErrorId -like 'FletcheryQueueUnavailable*' -and (Test-Path -LiteralPath $Paths.LeaseFile)) 'a broken hold is kept and nothing starts'
    Assert (-not (Get-FletcheryQueueStatus $Paths).free) 'and never reads as free'
    Remove-Item -LiteralPath $Paths.LeaseFile
    $Lock = [IO.File]::Open((Join-Path $Q 'heavy.queue'), 'Create')   # the line is a file, not a folder: it cannot be used
    try { $E = Get-Failure { Enter-FletcheryQueue -Paths ([pscustomobject]@{ Folder = $Q; LeaseFile = (Join-Path $Q 'heavy.queue\heavy.json'); Tickets = (Join-Path $Q 'none'); Priority = (Join-Path $Q 'none.json'); Machine = ''; Source = '' }) -Purpose 'x' -Workspace $Work -WaitMinutes 0 } }
    finally { $Lock.Dispose(); Remove-Item -LiteralPath (Join-Path $Q 'heavy.queue') }
    Assert ($E -and $E.FullyQualifiedErrorId -like 'FletcheryQueueUnavailable*') 'a queue folder that cannot be written starts nothing'

    # ---- a holder that crashed ----
    Write-Json $Paths.LeaseFile (Get-DeadHold $Work)
    $Mock = ${function:global:Get-CimInstance}
    ${function:global:Get-CimInstance} = { [pscustomobject]@{ ProcessId = 1; ParentProcessId = 0; Name = 'UnrealEditor.exe'; CommandLine = ''; ExecutablePath = '' } }
    $E = Get-Failure { Enter-FletcheryQueue -Paths $Paths -Purpose 'x' -Workspace $Work -WaitMinutes 0 }
    ${function:global:Get-CimInstance} = $Mock
    Assert ($E -and $E.Exception.Message -match 'Cannot inspect' -and (Test-Path -LiteralPath $Paths.LeaseFile)) 'a dead hold stays while an Unreal process cannot be inspected'
    Remove-Item -LiteralPath $Paths.LeaseFile
    Write-Json $Paths.LeaseFile (Get-DeadHold $Work)
    $Hold = Enter-FletcheryQueue -Paths $Paths -Purpose 'after a crash' -Workspace $Work -WaitMinutes 0
    Assert $Hold.Owned 'a dead run''s hold is reclaimed'
    Exit-FletcheryQueue $Hold
    $Dead = Get-DeadHold $Work; $Dead.pid = $PID
    Write-Json $Paths.LeaseFile $Dead
    $Hold = Enter-FletcheryQueue -Paths $Paths -Purpose 'after a recycled ID' -Workspace $Work -WaitMinutes 0
    Assert $Hold.Owned 'a recycled process ID does not keep a dead hold alive'
    Exit-FletcheryQueue $Hold
    Write-Json $Paths.LeaseFile (Get-DeadHold $Work)
    $Left = Start-Hidden $Shell "-NoProfile -Command `"Start-Sleep 60; '$Work\x'`"" 'left'
    $E = Get-Failure { Enter-FletcheryQueue -Paths $Paths -Purpose 'too early' -Workspace $Work -WaitMinutes 0 }
    Assert ($E -and $E.FullyQualifiedErrorId -like 'FletcheryQueueUnavailable*' -and $E.Exception.Message -match 'remains') 'a dead run whose process tree still works there keeps the PC'
    Stop-Process -Id $Left.Id -Force; $Left.WaitForExit()
    Remove-Item -LiteralPath $Paths.LeaseFile
    Write-Json $Paths.LeaseFile @{ schemaVersion = 1; runId = '7'; attempt = '1'; workspaces = @($Work); acquiredUtc = '2020-01-01T00:00:00Z' }
    $E = Get-Failure { Enter-FletcheryQueue -Paths $Paths -Purpose 'x' -Workspace $Work -WaitMinutes 0 }
    Assert ($E -and $E.Exception.Message -match 'CI run 7') 'a CI run''s hold never expires by itself'
    Remove-Item -LiteralPath $Paths.LeaseFile

    # ---- CI runs ----
    Enter-FletcheryQueueRun -LeaseFile $Paths.LeaseFile -RunId 9 -Attempt 1 -Workspace $Work
    Assert ([bool](Get-Failure { Exit-FletcheryQueueRun -LeaseFile $Paths.LeaseFile -RunId 9 -Attempt 2 }) -and (Test-Path -LiteralPath $Paths.LeaseFile)) 'another attempt cannot release a CI hold'
    Assert ([bool](Get-Failure { Enter-FletcheryQueueRun -LeaseFile $Paths.LeaseFile -RunId 10 -Attempt 1 -Workspace $Work })) 'a second CI run is an error'
    Exit-FletcheryQueueRun -LeaseFile $Paths.LeaseFile -RunId 9 -Attempt 1
    Assert (-not (Test-Path -LiteralPath $Paths.LeaseFile)) 'its own run releases it'

    # ---- taking turns ----
    $Q = New-Folder 'turns'; $Paths = Get-FletcheryQueuePaths -Folder $Q; $Log = New-Folder 'turns-log'
    $Keep = Join-Path $Log 'keep-first'; [IO.File]::WriteAllText($Keep, '')      # a fixed time was too short on a busy machine
    $First = Start-Worker $Q 'first' $Log
    Wait-Until { Test-Path -LiteralPath $Paths.LeaseFile } 'the first worker'
    $All = @($First)
    foreach ($Name in 'second', 'third') {
        $All += Start-Worker $Q $Name $Log -Project $(if ($Name -eq 'second') { 'Quarry' } else { 'Harbor' })
        Wait-Until { @(Get-FletcheryQueueTickets $Paths | Where-Object Purpose -match $Name).Count -eq 1 } "$Name's ticket"
    }
    $All += Start-Worker $Q 'build' $Log -Rank 1
    Wait-Until { @(Get-FletcheryQueueTickets $Paths).Count -eq 3 } 'the build''s ticket'
    $Status = Get-FletcheryQueueStatus $Paths
    Assert (-not $Status.free -and $Status.holderAlive -and $Status.waiting.Count -eq 3 -and $Status.waiting[0].purpose -match 'build' -and $Status.waiting[1].project -eq 'Quarry') 'status shows the holder, the line and each project'
    Wait-Until { (Get-Said 'third') -match 'in use by .*first.*Place 3 in line, after: .*build; .*second' } 'the last run to say its place'
    Assert $true 'a waiting run says who has the PC, its place in the line and what is ahead'
    # A waiting run that dies: nothing keeps its ticket fresh, so it stops counting.
    $Dead = Start-Worker $Q 'gone' $Log -Rank 1
    Wait-Until { @(Get-FletcheryQueueTickets $Paths | Where-Object Purpose -match 'gone').Count -eq 1 } 'the ticket of the run that will die'
    Stop-Process -Id $Dead.Id -Force; $Dead.WaitForExit()
    $Left = @(Get-FletcheryQueueTickets $Paths | Where-Object Purpose -match 'gone')[0]
    (Get-Item -LiteralPath $Left.Path).LastWriteTimeUtc = [datetime]::UtcNow.AddMinutes(-4)
    Assert (@(Get-FletcheryQueueTickets $Paths).Count -eq 3) 'a waiting run that died loses its place'
    Remove-Item -LiteralPath $Keep
    foreach ($Process in $All) { if (-not $Process.WaitForExit(90000)) { throw 'FAILED: a worker did not end' } }
    Assert ((Get-Order $Log) -join ' ' -eq 'start-first end-first start-build end-build start-second end-second start-third end-third') 'builds first, then first come first served, across two projects'
    $Log = New-Folder 'crowd-log'
    $All = @(1..6 | ForEach-Object { Start-Worker $Q "crowd$_" $Log -HoldMs 150 -Project $(if ($_ % 2) { 'Harbor' } else { 'Quarry' }) })
    foreach ($Process in $All) { if (-not $Process.WaitForExit(120000)) { throw 'FAILED: a worker did not end' } }
    Assert (@(Get-Order $Log).Count -eq 12) 'six runs of two projects at once all get a turn'
    Assert-OneAtATime $Log 'and never two at a time'
    Assert (@(Get-FletcheryQueueTickets $Paths).Count -eq 0 -and -not (Test-Path -LiteralPath $Paths.LeaseFile)) 'nothing is left behind'
    $Log = New-Folder 'crash-log'
    $Crash = Start-Worker $Q 'crash' $Log -HoldMs 60000
    Wait-Until { @(Get-Order $Log).Count -eq 1 } 'the run that will crash'
    $Next = Start-Worker $Q 'next' $Log -HoldMs 100
    Wait-Until { @(Get-FletcheryQueueTickets $Paths).Count -eq 1 } 'the run behind it'
    Stop-Process -Id $Crash.Id -Force
    Assert ($Next.WaitForExit(60000) -and ((Get-Order $Log) -contains 'end-next')) 'the next run goes on after the holder crashed'

    # ---- priority work ----
    Write-Json $Paths.Priority @{ why = 'release 12'; pid = 1 }
    $E = Get-Failure { Enter-FletcheryQueue -Paths $Paths -Purpose 'x' -Workspace $Q -WaitMinutes 0 }
    Assert ($E -and $E.Exception.Message -match 'priority work \(release 12\)') 'a fresh priority marker holds ordinary work back'
    $Hold = Enter-FletcheryQueue -Paths $Paths -Purpose 'release 12' -Workspace (Join-Path $Q 'w') -WaitMinutes 0 -Rank 0
    Assert $Hold.Owned 'but not the priority work itself'
    Exit-FletcheryQueue $Hold
    (Get-Item -LiteralPath $Paths.Priority).LastWriteTimeUtc = [datetime]::UtcNow.AddMinutes(-4)
    $Hold = Enter-FletcheryQueue -Paths $Paths -Purpose 'x' -Workspace (Join-Path $Q 'w') -WaitMinutes 0
    Assert $Hold.Owned 'a marker nobody refreshes stops counting'
    Exit-FletcheryQueue $Hold

    # ---- a long wait ----
    $Module = Get-Module FletcheryQueue; $Every = & $Module { $script:ReportMinutes }
    Write-Json $Paths.Priority @{ why = 'release 13'; pid = 1 }
    & $Module { $script:ReportMinutes = 0 }
    $Looks = New-Object Collections.Generic.List[double]
    $Pause = {
        param($Ms)
        $File = @(Get-ChildItem -LiteralPath $Paths.Tickets -Filter '*.json' | Sort-Object Name)[-1]     # behind the dead run's old one
        $Looks.Add(([datetime]::UtcNow - $File.LastWriteTimeUtc).TotalMinutes)
        if ($Looks.Count -eq 1) { $File.LastWriteTimeUtc = [datetime]::UtcNow.AddMinutes(-2) }
        elseif ($Looks.Count -eq 2) { Remove-Item -LiteralPath $File.FullName }
        else { throw 'STOPPED-BY-CALLER' }
    }
    $Text = @(& { $null = Get-Failure { Enter-FletcheryQueue -Paths $Paths -Purpose 'x' -Workspace $Q -WaitMinutes 480 -Pause $Pause } } 6>&1 | ForEach-Object { "$_" })
    & $Module { param($Value) $script:ReportMinutes = $Value } $Every
    Remove-Item -LiteralPath $Paths.Priority
    Assert ($Looks.Count -eq 3 -and $Looks[1] -lt 1) 'a run keeps its place fresh while priority work is waited for'
    Assert ($Looks.Count -eq 3 -and $Looks[2] -lt 1) 'and takes a new one when its ticket is gone'
    Assert ($Text[0] -match 'waits up to 480 min.*release 13.*First in line' -and $Text[1] -match '^Still queued after 0 of up to 480 min.*release 13') 'it goes on saying where it stands'

    # ---- a caller with its own line and its own way to stop waiting ----
    $Seen = New-Object Collections.Generic.List[string]
    $E = Get-Failure { Enter-FletcheryQueue -Paths $Paths -Purpose 'x' -Workspace $Q -WaitMinutes 5 -AheadOf { param($Ticket) [pscustomobject]@{ Purpose = "someone $([bool]$Ticket)" } } -Pause { param($Ms) $Seen.Add("$Ms"); if ($Seen.Count -ge 2) { throw 'STOPPED-BY-CALLER' } } }
    Assert ($E -and $E.Exception.Message -eq 'STOPPED-BY-CALLER' -and @(Get-FletcheryQueueTickets $Paths).Count -eq 0) 'a caller can stop the wait, and its ticket goes with it'

    # ---- the stall watch ----
    $Hold = Enter-FletcheryQueue -Paths $Paths -Purpose 'stalls' -Workspace (Join-Path $Q 'w') -WaitMinutes 0
    $Stuck = Start-Hidden $Shell '-NoProfile -Command Start-Sleep 120' 'stuck'
    $Stalled = Wait-FletcheryQueue -Process $Stuck -Hold $Hold -Progress { $false } -StallMinutes 0.02 -IntervalSeconds 1
    Assert ($Stalled -and $Stuck.WaitForExit(5000) -and -not (Test-Path -LiteralPath $Paths.LeaseFile)) 'a stalled run is stopped and gives the PC back'

    # ---- the command line ----
    $Q = New-Folder 'cli'; $Paths = Get-FletcheryQueuePaths -Folder $Q; $Base = "-NoProfile -ExecutionPolicy Bypass -File `"$Cli`""
    $Windows = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
    function Invoke-Cli([string]$Arguments, [string]$Label) { $P = Start-Hidden $Shell "$Base $Arguments" $Label; if (-not $P.WaitForExit(90000)) { throw "FAILED: $Label did not end" }; return $P.ExitCode }
    $Code = Invoke-Cli 'status' 'c-unset'
    Assert ($Code -eq 2 -and (Get-Said 'c-unset') -match 'not set up') 'the command line fails closed on a machine nobody set up'
    $Code = Invoke-Cli "run -Folder `"$Q`" -Purpose hello -Project Quarry -WorkingDirectory `"$Q`" -Executable `"$Windows`" -Arguments `"-NoProfile -Command [Console]::Out.WriteLine('said-'+(Test-Path heavy.json)+'-'+[bool]`$env:FLETCHERY_QUEUE_HOLD);exit 7`"" 'c-run'
    Assert ($Code -eq 7 -and (Get-Said 'c-run') -match 'said-True-True') 'run holds the PC, passes the output on and answers with the program''s code'
    Assert (-not (Test-Path -LiteralPath $Paths.LeaseFile)) 'and frees the PC'
    $Holder = Start-Hidden $Shell '-NoProfile -Command Start-Sleep 120' 'holder'
    $Code = Invoke-Cli "take -Folder `"$Q`" -Purpose outside -Workspace `"$(Join-Path $Q 'w')`" -ProcessId $($Holder.Id) -WaitMinutes 0" 'c-take'
    Assert ($Code -eq 0 -and (Get-Said 'c-take') -match 'TOKEN:([0-9a-f]{32})') 'take prints a token'
    $Token = $Matches[1]
    $Code = Invoke-Cli "run -Folder `"$Q`" -Purpose late -WorkingDirectory `"$Q`" -WaitMinutes 0 -Executable `"$Windows`" -Arguments `"-NoProfile -Command Set-Content ran 1`"" 'c-busy'
    Assert ($Code -eq 2 -and (Get-Said 'c-busy') -match 'NO RESULT' -and -not (Test-Path (Join-Path $Q 'ran'))) 'run answers 2 and starts nothing when the turn does not come'
    $Code = Invoke-Cli "status -Folder `"$Q`" -Json" 'c-json'
    Assert ($Code -eq 0 -and ((Get-Said 'c-json') | ConvertFrom-Json).purpose -eq 'outside') 'status -Json names the purpose'
    Assert ((Invoke-Cli "release -Folder `"$Q`" -Token nope" 'c-wrong') -eq 1 -and (Test-Path -LiteralPath $Paths.LeaseFile)) 'release refuses a wrong token'
    Assert ((Invoke-Cli "release -Folder `"$Q`" -Token $Token" 'c-right') -eq 0 -and -not (Test-Path -LiteralPath $Paths.LeaseFile)) 'release frees the PC with the right one'
    Stop-Process -Id $Holder.Id -Force

    $Kid = Join-Path $Root 'kid.ps1'
    "`$C = Start-Process powershell.exe -ArgumentList '-NoProfile -Command Start-Sleep 120' -WindowStyle Hidden -PassThru; Set-Content -LiteralPath '$Root\kids.txt' `"`$PID `$(`$C.Id)`"; Start-Sleep 120" | Set-Content -LiteralPath $Kid
    $Run = Start-Hidden $Shell "$Base run -Folder `"$Q`" -Purpose dies -WorkingDirectory `"$Q`" -Executable `"$Windows`" -Arguments `"-NoProfile -ExecutionPolicy Bypass -File $Kid`"" 'c-dies'
    Wait-Until { (Test-Path "$Root\kids.txt") -and (Get-Content "$Root\kids.txt") } 'the program and its child'
    $Ids = @((Get-Content "$Root\kids.txt") -split ' ' | ForEach-Object { [int]$_ })
    Stop-Process -Id $Run.Id -Force
    Wait-Until { -not @(Get-Process -Id $Ids -ErrorAction SilentlyContinue).Count } 'the killed run''s processes to end' 20
    Assert $true 'killing run ends the program and everything it started'
    $Hold = Enter-FletcheryQueue -Paths $Paths -Purpose 'after' -Workspace (Join-Path $Q 'w') -WaitMinutes 1 -PollSeconds 0.2
    Assert $Hold.Owned 'and the next run can take the PC'
    Exit-FletcheryQueue $Hold
    $Code = Invoke-Cli "run -Folder `"$Q`" -Purpose quiet -WorkingDirectory `"$Q`" -StallMinutes 0.03 -Watch `"$(Join-Path $Q 'no.log')`" -Executable `"$Windows`" -Arguments `"-NoProfile -Command Start-Sleep 90`"" 'c-stall'
    Assert ($Code -eq 1 -and (Get-Said 'c-stall') -match 'RESULT: FAIL \(stalled') 'run stops a program that stopped moving'
    Assert ((Invoke-Cli 'setup' 'c-setup0') -eq 1) 'setup makes you say which folder'
    Assert ((Invoke-Cli 'setup -New' 'c-setup1') -eq 0 -and (Invoke-Cli 'status' 'c-ready') -eq 0) 'setup -New gives a new machine its queue'

    # ---- a run that was killed with everything around it ----
    # Its hold names the job object of its program ("bound"). When that is gone nothing of the run can be left, so a
    # process that only names the folder, or an Unreal of another account, no longer keeps the PC taken.
    Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class QueueTestJob {
    [StructLayout(LayoutKind.Sequential)] struct Security { public int size; public IntPtr descriptor; public int inherit; }
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)] static extern IntPtr CreateJobObject(ref Security security, string name);
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)] static extern IntPtr OpenJobObject(uint access, bool inherit, string name);
    [DllImport("advapi32.dll", CharSet=CharSet.Unicode, SetLastError=true)] static extern bool ConvertStringSecurityDescriptorToSecurityDescriptor(string text, int revision, out IntPtr descriptor, IntPtr size);
    [DllImport("kernel32.dll")] public static extern bool CloseHandle(IntPtr handle);
    public static IntPtr Open(string name) { return OpenJobObject(4, false, name); }
    public static IntPtr Create(string name, string sddl) {
        Security security = new Security(); security.size = Marshal.SizeOf(typeof(Security));
        if (!ConvertStringSecurityDescriptorToSecurityDescriptor(sddl, 1, out security.descriptor, IntPtr.Zero)) throw new Exception("descriptor");
        return CreateJobObject(ref security, name);
    }
}
"@
    $Q = New-Folder 'killed'; $Paths = Get-FletcheryQueuePaths -Folder $Q; $Work = New-Folder 'killed-work'
    function New-BoundName { return "Global\FletcheryQueue-$([guid]::NewGuid().ToString('N'))" }
    function Start-Run([string]$Label) {
        # A run whose program starts a child. Returns the run, its hold and the IDs of the two.
        $Ids = Join-Path $Root "$Label.ids"; $Script = Join-Path $Root "$Label.ps1"
        "`$C = Start-Process powershell.exe -ArgumentList '-NoProfile -Command Start-Sleep 300' -WindowStyle Hidden -PassThru; Set-Content -LiteralPath '$Ids' `"`$PID `$(`$C.Id)`"; Start-Sleep 300" | Set-Content -LiteralPath $Script
        $Run = Start-Hidden $Shell "$Base run -Folder `"$Q`" -Purpose $Label -WorkingDirectory `"$Work`" -Executable `"$Windows`" -Arguments `"-NoProfile -ExecutionPolicy Bypass -File $Script`"" $Label
        Wait-Until { (Test-Path $Ids) -and (Get-Content $Ids) } "$Label's program"
        return [pscustomobject]@{ Run = $Run; Hold = (Read-FletcheryQueueHold -LeaseFile $Paths.LeaseFile); Ids = @((Get-Content $Ids) -split ' ' | ForEach-Object { [int]$_ }) }
    }
    function Test-Running([int[]]$Ids) { return @(Get-Process -Id $Ids -ErrorAction SilentlyContinue).Count }
    $Names = Start-Hidden $Shell "-NoProfile -Command `"Start-Sleep 600; '$Work\x'`"" 'names'       # has nothing to do with the run
    $Mock = ${function:global:Get-CimInstance}
    ${function:global:Get-CimInstance} = { CimCmdlets\Get-CimInstance @args; [pscustomobject]@{ ProcessId = 1; ParentProcessId = 0; Name = 'UnrealEditor-Cmd.exe'; CommandLine = ''; ExecutablePath = '' } }

    $One = Start-Run 'k-tree'
    Assert ($One.Hold.bound -cmatch '^Global\\FletcheryQueue-[0-9a-f]{32}$' -and $One.Hold.schemaVersion -eq 1) 'the hold of run names its job object'
    Assert (-not (Clear-FletcheryQueueStaleHold -LeaseFile $Paths.LeaseFile) -and (Test-Path -LiteralPath $Paths.LeaseFile)) 'a live run is never cleared'
    foreach ($Id in @($One.Run.Id) + $One.Ids) { Stop-Process -Id $Id -Force -ErrorAction SilentlyContinue }
    $Text = @(& { $script:After = Enter-FletcheryQueue -Paths $Paths -Purpose 'after a kill' -Workspace $Work -WaitMinutes 1 -PollSeconds 0.2 } 6>&1 | ForEach-Object { "$_" }) -join ' '
    Assert ($After.Owned -and $Text -match 'Windows ended everything it started') 'the hold of a killed run is cleared, whoever else names its folder'
    Assert (-not ([IO.File]::ReadAllText($Paths.LeaseFile) -match 'bound')) 'a script that takes the PC is not bound'
    Exit-FletcheryQueue $After

    # The run is gone, but its program is not: someone else has the job object open.
    $Two = Start-Run 'k-held'
    $Handle = [QueueTestJob]::Open($Two.Hold.bound)
    Assert ($Handle -ne [IntPtr]::Zero) 'the job object is there while the run is'
    Stop-Process -Id $Two.Run.Id -Force; $Two.Run.WaitForExit()
    $E = Get-Failure { Clear-FletcheryQueueStaleHold -LeaseFile $Paths.LeaseFile }
    Assert ($E -and $E.Exception.Message -match 'job object' -and (Test-Running $Two.Ids) -eq 2 -and (Test-Path -LiteralPath $Paths.LeaseFile)) 'a hold stays while its program still runs, also when the run is gone'
    $null = [QueueTestJob]::CloseHandle($Handle)
    Assert ([bool](Clear-FletcheryQueueStaleHold -LeaseFile $Paths.LeaseFile) -and (Test-Running $Two.Ids) -eq 0) 'and is cleared once Windows has ended it'

    # Killed after it took the PC and before it started its program; several runs find it at once.
    $Early = Join-Path $Root 'early.ps1'
    "Import-Module '$(Join-Path $Source 'FletcheryQueue.psm1')' -DisableNameChecking
Add-Type -MemberDefinition '[DllImport(`"kernel32.dll`", CharSet=CharSet.Unicode)] public static extern IntPtr CreateJobObject(IntPtr a, string n);' -Name J -Namespace T
`$Name = '$(New-BoundName)'; `$null = [T.J]::CreateJobObject([IntPtr]::Zero, `$Name)
`$null = Enter-FletcheryQueue -Paths (Get-FletcheryQueuePaths -Folder '$Q') -Purpose early -Workspace '$Work' -WaitMinutes 1 -Bound `$Name
Start-Sleep 300" | Set-Content -LiteralPath $Early
    $Run = Start-Hidden $Shell "-NoProfile -ExecutionPolicy Bypass -File `"$Early`"" 'k-early'
    Wait-Until { Test-Path -LiteralPath $Paths.LeaseFile } 'the run without a program'
    $Log = New-Folder 'killed-log'
    $All = @(1..3 | ForEach-Object { Start-Worker $Q "finds$_" $Log -HoldMs 300 })
    Wait-Until { @(Get-FletcheryQueueTickets $Paths).Count -eq 3 } 'three runs in line'
    Stop-Process -Id $Run.Id -Force
    foreach ($Process in $All) { if (-not $Process.WaitForExit(120000)) { throw 'FAILED: a worker did not end' } }
    Assert (@(Get-Order $Log).Count -eq 6) 'a run killed before its program started blocks nobody'
    Assert-OneAtATime $Log 'and runs that find it together still go one at a time'

    # What the field may and may not do. Every one of these holds is dead, and its folder is still named by a process.
    function Set-Hold([hashtable]$More) { $Dead = Get-DeadHold $Work; $Dead.host = [Environment]::MachineName; foreach ($Key in $More.Keys) { $Dead[$Key] = $More[$Key] }; Write-Json $Paths.LeaseFile $Dead }
    function Test-Stays([string]$Why, [string]$Message) {
        $E = Get-Failure { Clear-FletcheryQueueStaleHold -LeaseFile $Paths.LeaseFile }
        Assert ($E -and $E.Exception.Message -match $Why -and (Test-Path -LiteralPath $Paths.LeaseFile)) $Message
    }
    $Strict = 'remains|Cannot inspect'
    Set-Hold @{}; Test-Stays $Strict 'a hold without the field keeps the strict rule'
    foreach ($Bad in 'yes', '', 'Local\FletcheryQueue-0123456789abcdef0123456789abcdef', 'Global\FletcheryQueue-1', $true) { Set-Hold @{ bound = $Bad }; Test-Stays $Strict "so does one with a field that says '$Bad'" }
    Set-Hold @{ bound = (New-BoundName); host = 'NODE-01' }; Test-Stays $Strict 'and one from another machine'
    $Name = New-BoundName; $Handle = [QueueTestJob]::Create($Name, 'D:(D;;GA;;;WD)')
    Assert ($Handle -ne [IntPtr]::Zero -and [QueueTestJob]::Open($Name) -eq [IntPtr]::Zero) 'a job object this account may not open'
    Set-Hold @{ bound = $Name }; Test-Stays 'job object' 'counts as still there'
    $null = [QueueTestJob]::CloseHandle($Handle)
    $Name = New-BoundName; $Event = New-Object Threading.EventWaitHandle $false, ([Threading.EventResetMode]::ManualReset), $Name
    Set-Hold @{ bound = $Name }; Test-Stays 'job object' 'and so does any answer but "not found"'
    $Event.Dispose()
    Set-Hold @{ bound = (New-BoundName); pid = $PID; processStartUtc = (Get-Process -Id $PID).StartTime.ToUniversalTime().ToString('o') }
    Assert (-not (Clear-FletcheryQueueStaleHold -LeaseFile $Paths.LeaseFile) -and (Test-Path -LiteralPath $Paths.LeaseFile)) 'a live holder keeps the PC even without its job object'
    Set-Hold @{ bound = (New-BoundName); pid = $PID }
    Assert ([bool](Clear-FletcheryQueueStaleHold -LeaseFile $Paths.LeaseFile)) 'its process ID in other hands does not'
    ${function:global:Get-CimInstance} = $Mock

    # Only run may say it.
    Assert ([bool](Get-Failure { Enter-FletcheryQueue -Paths $Paths -Purpose 'x' -Workspace $Work -WaitMinutes 0 -Bound (New-BoundName) }) -and -not (Test-Path -LiteralPath $Paths.LeaseFile)) 'a job object that is not there is refused'
    $Name = New-BoundName; $Handle = [QueueTestJob]::Create($Name, 'D:(A;;GA;;;WD)')
    Assert ([bool](Get-Failure { Enter-FletcheryQueue -Paths $Paths -Purpose 'x' -Workspace $Work -WaitMinutes 0 -Bound $Name -ProcessId $Names.Id }) -and -not (Test-Path -LiteralPath $Paths.LeaseFile)) 'and so is one for another process'
    $null = [QueueTestJob]::CloseHandle($Handle)
    Assert ((Invoke-Cli "take -Folder `"$Q`" -Purpose outside -Workspace `"$Work`" -ProcessId $($Names.Id) -WaitMinutes 0" 'k-take') -eq 0) 'take holds the PC'
    $Before = [IO.File]::ReadAllText($Paths.LeaseFile); $Token = ($Before | ConvertFrom-Json).token
    $env:FLETCHERY_QUEUE_HOLD = $Token
    $Code = Invoke-Cli "run -Folder `"$Q`" -Purpose inner -WorkingDirectory `"$Work`" -Executable `"$Windows`" -Arguments `"-NoProfile -Command exit 3`"" 'k-inner'
    Clear-QueueEnv
    Assert ($Code -eq 3 -and $Before -notmatch 'bound' -and [IO.File]::ReadAllText($Paths.LeaseFile) -ceq $Before) 'neither take nor a run inside it marks the hold'
    $null = Remove-FletcheryQueueHold -LeaseFile $Paths.LeaseFile -Token $Token
    $Script = Join-Path $Root 'outer.ps1'; $Copy = Join-Path $Root 'outer'
    "Copy-Item '$($Paths.LeaseFile)' '$Copy.1'; & '$Windows' -NoProfile -ExecutionPolicy Bypass -File '$Cli' run -Folder '$Q' -Purpose inner -WorkingDirectory '$Work' -Executable '$Windows' -Arguments '-NoProfile -Command exit 4'; `$Code = `$LASTEXITCODE; Copy-Item '$($Paths.LeaseFile)' '$Copy.2'; exit `$Code" | Set-Content -LiteralPath $Script
    $Code = Invoke-Cli "run -Folder `"$Q`" -Purpose outer -WorkingDirectory `"$Work`" -Executable `"$Windows`" -Arguments `"-NoProfile -ExecutionPolicy Bypass -File $Script`"" 'k-outer'
    Assert ($Code -eq 4 -and [IO.File]::ReadAllText("$Copy.1") -ceq [IO.File]::ReadAllText("$Copy.2") -and -not (Test-Path -LiteralPath $Paths.LeaseFile)) 'a run inside a run leaves its parent''s hold as it is'
    Enter-FletcheryQueueRun -LeaseFile $Paths.LeaseFile -RunId 9 -Attempt 1 -Workspace (New-Folder 'ci-work')
    Assert ([IO.File]::ReadAllText($Paths.LeaseFile) -notmatch 'bound') 'a CI run''s hold is not bound'
    Remove-Item -LiteralPath $Paths.LeaseFile
    Stop-Process -Id $Names.Id -Force

    # ---- copies ----
    $Copy = Join-Path $env:LOCALAPPDATA 'Programs\Fletchery\fletchery\FletcheryQueue.psm1'
    [void][IO.Directory]::CreateDirectory((Split-Path -Parent $Copy))
    Assert ((Find-FletcheryQueueModule) -eq '') 'without an installed Fletchery a project uses its own copy'
    foreach ($Case in @('1.2.2', $Copy), @('1.1.0', ''), @('2.0.0', '')) {
        [IO.File]::WriteAllText($Copy, "# FletcheryQueue-Version: $($Case[0])`r`n")
        Assert ((Find-FletcheryQueueModule) -eq $Case[1]) "an installed copy of version $($Case[0]) is $(if ($Case[1]) { 'used' } else { 'not used' })"
    }
    Write-Host "PASS: $Count checks (PowerShell $($PSVersionTable.PSVersion))"
} finally {
    foreach ($Process in $Started) { if (-not $Process.HasExited) { Stop-Process -Id $Process.Id -Force -ErrorAction SilentlyContinue } }
    Clear-QueueEnv
    foreach ($Name in $Saved.Keys) { [Environment]::SetEnvironmentVariable($Name, $Saved[$Name]) }
    Remove-Item -LiteralPath $Root -Recurse -Force -ErrorAction SilentlyContinue
}
