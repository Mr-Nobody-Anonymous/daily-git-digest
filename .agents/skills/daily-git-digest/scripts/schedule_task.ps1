<#
.SYNOPSIS
    Manages a Windows Scheduled Task for Daily Git Digest automated execution.

.DESCRIPTION
    Provides Register, Status, RunNow, DryRun, and Unregister actions for running
    the Daily Git Digest generator on a local schedule across one or more repositories.
#>

param (
    [ValidateSet("Register", "Status", "RunNow", "DryRun", "Unregister")]
    [string]$Action = "Status",

    [string]$DailyTime = "09:00",

    [string]$RepoPath = "",

    [string]$ScanDir = "",

    [string]$ConfigPath = "",

    [string]$OutputDir = "reports",

    [string]$Formats = "markdown",

    [switch]$UpdateReleaseNotes,

    [switch]$IncludeGitHub,

    [switch]$AuditHealth,

    [bool]$SkipAutomated = $true
)

function Resolve-RepoRoot {
    param([string]$RequestedPath)
    if ($RequestedPath) {
        return (Resolve-Path $RequestedPath).Path
    }
    $skillAnchor = Resolve-Path "$PSScriptRoot\..\..\..\.." -ErrorAction SilentlyContinue
    if ($skillAnchor -and (Test-Path (Join-Path $skillAnchor.Path ".git"))) {
        return $skillAnchor.Path
    }
    $gitTop = & git rev-parse --show-toplevel 2>$null
    if ($LASTEXITCODE -eq 0 -and $gitTop) {
        return (Resolve-Path $gitTop.Trim()).Path
    }
    return (Get-Location).Path
}

function Resolve-PythonExecutable {
    $candidates = @()
    foreach ($name in @("python.exe", "python3.exe", "python", "py.exe")) {
        $cmds = Get-Command $name -All -ErrorAction SilentlyContinue
        foreach ($c in $cmds) {
            if ($c.Source -and ($c.Source -notlike "*\Microsoft\WindowsApps\*")) {
                $candidates += $c.Source
            }
        }
    }
    if ($candidates.Count -gt 0) {
        return $candidates[0]
    }
    return $null
}

$ResolvedTarget = if ($ScanDir) { (Resolve-Path $ScanDir).Path } else { Resolve-RepoRoot $RepoPath }
$SafeName = ((Split-Path $ResolvedTarget -Leaf) -replace "[^A-Za-z0-9._-]", "_")
$TaskName = "DailyGitDigest-$SafeName"
$ScriptPath = Join-Path $PSScriptRoot "digest_generator.py"

if (-not (Test-Path $ScriptPath)) {
    Write-Error "digest_generator.py not found at '$ScriptPath'."
    exit 1
}

$PythonExe = Resolve-PythonExecutable
if (-not $PythonExe) {
    Write-Error "No usable Python executable was found in PATH (excluding WindowsApps Store alias)."
    exit 1
}

$DryArgs = @($ScriptPath)
if ($ConfigPath) {
    $DryArgs += @("--config", (Resolve-Path $ConfigPath).Path)
} elseif ($ScanDir) {
    $DryArgs += @("--scan-dir", $ResolvedTarget)
} else {
    $DryArgs += @("--repo-path", $ResolvedTarget)
}
$DryArgs += @("--output-dir", $OutputDir)
if ($Formats) {
    $fmtList = @($Formats -split "[,\s]+" | Where-Object { $_ })
    if ($fmtList.Count -gt 0) {
        $DryArgs += @("--format") + $fmtList
    }
}
if ($UpdateReleaseNotes) { $DryArgs += "--update-release-notes" }
if ($SkipAutomated) { $DryArgs += @("--skip-automated", "--skip-if-empty") }
if ($IncludeGitHub) { $DryArgs += "--github" }
if ($AuditHealth) { $DryArgs += "--audit-health" }

$ArgumentString = ($DryArgs | ForEach-Object {
    if ($_ -match "\s") { "`"$_`"" } else { $_ }
}) -join " "

switch ($Action) {
    "Register" {
        if ($DailyTime -notmatch "^([01]?\d|2[0-3]):[0-5]\d$") {
            Write-Error "Invalid -DailyTime '$DailyTime'. Expected HH:mm (24-hour format)."
            exit 1
        }
        $TimeParts = $DailyTime.Split(":")
        $TriggerTime = (Get-Date).Date.AddHours([int]$TimeParts[0]).AddMinutes([int]$TimeParts[1])
        $TaskAction = New-ScheduledTaskAction -Execute $PythonExe -Argument $ArgumentString -WorkingDirectory $ResolvedTarget
        $TaskTrigger = New-ScheduledTaskTrigger -Daily -At $TriggerTime
        $TaskSettings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable

        Register-ScheduledTask -TaskName $TaskName -Action $TaskAction -Trigger $TaskTrigger -Settings $TaskSettings -Description "Runs Daily Git & Project Digest generation for $SafeName" -Force | Out-Null
        Write-Host "Registered scheduled task '$TaskName' daily at $DailyTime using $PythonExe." -ForegroundColor Green
    }

    "Status" {
        Write-Host "Checking status for task '$TaskName'..." -ForegroundColor Cyan
        $Task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        if ($Task) {
            $Info = Get-ScheduledTaskInfo -TaskName $TaskName
            Write-Host "Task Name:    $($Task.TaskName)"
            Write-Host "State:        $($Task.State)"
            Write-Host "Last Run:     $($Info.LastRunTime)"
            Write-Host "Last Result:  $($Info.LastTaskResult)"
            Write-Host "Next Run:     $($Info.NextRunTime)"
        } else {
            Write-Host "Task '$TaskName' is not registered." -ForegroundColor Yellow
            Write-Host "To register: .\schedule_task.ps1 -Action Register -DailyTime `"09:00`""
        }
    }

    "RunNow" {
        Write-Host "Running '$TaskName' via scheduled task..." -ForegroundColor Cyan
        Start-ScheduledTask -TaskName $TaskName
        Write-Host "Task triggered." -ForegroundColor Green
    }

    "DryRun" {
        Write-Host "Running dry-run: $PythonExe $ArgumentString --dry-run" -ForegroundColor Cyan
        & $PythonExe @DryArgs "--dry-run"
        exit $LASTEXITCODE
    }

    "Unregister" {
        Write-Host "Unregistering task '$TaskName'..." -ForegroundColor Cyan
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
        Write-Host "Task unregistered (if it existed)." -ForegroundColor Green
    }
}
