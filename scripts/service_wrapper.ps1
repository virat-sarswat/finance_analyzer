# Runs as the child process of FinanceAnalyzerService.exe (LocalSystem). Sets up an
# environment sane enough for npm/node/python to run under a service account, waits
# for MongoDB to be ready, clears a stale listener on the target port if one is left
# over from a previous crash, then execs the real command in the foreground.

param (
    [string]$Component,
    [string]$WorkingDir,
    [string]$Command,
    [string]$CommandArgs,
    [string]$WaitForMongo = "false"
)

$Root = Split-Path -Parent -Path (Split-Path -Parent -Path $MyInvocation.MyCommand.Definition)

# 1. Log to logs\services.log
$LogFile = Join-Path $Root "logs\services.log"
function Write-ServiceLog($Message) {
    try {
        $Timestamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
        "[$Timestamp] [$Component] $Message" | Out-File -FilePath $LogFile -Append -Encoding utf8
    } catch {
        Write-Host "LOG ERROR: $Message"
    }
}

Write-ServiceLog "--- Starting Service Wrapper ---"
Write-ServiceLog "Component: $Component"
Write-ServiceLog "WorkingDir: $WorkingDir"

# 2. Set essential environment variables for LocalSystem
# LocalSystem doesn't have a normal user profile, which breaks npm/node
$env:HOME = "C:\Users\Public"
$env:USERPROFILE = "C:\Users\Public"
$env:APPDATA = "C:\Users\Public\AppData\Roaming"
$env:LOCALAPPDATA = "C:\Users\Public\AppData\Local"
$env:PATH = "$env:PATH;C:\Program Files\nodejs;C:\Windows\System32"

if (-Not (Test-Path $env:APPDATA)) { New-Item -ItemType Directory -Force -Path $env:APPDATA | Out-Null }
if (-Not (Test-Path $env:LOCALAPPDATA)) { New-Item -ItemType Directory -Force -Path $env:LOCALAPPDATA | Out-Null }

# 3. Port occupancy check -- clear a stale listener left by a previous crash
$TargetPort = $null
if ($Component -eq "Backend") { $TargetPort = 8010 }
elseif ($Component -eq "Frontend") { $TargetPort = 5173 }

if ($TargetPort) {
    $existing = Get-NetTCPConnection -LocalPort $TargetPort -ErrorAction SilentlyContinue | Where-Object { $_.State -eq "Listen" }
    if ($existing) {
        $existingPid = $existing[0].OwningProcess
        Write-ServiceLog "CRITICAL: Port $TargetPort is already in use by PID $existingPid. Attempting to kill old process..."
        Stop-Process -Id $existingPid -Force -ErrorAction SilentlyContinue
        Start-Sleep 2
    }
}

# 4. Wait for MongoDB if requested (backend needs it; frontend doesn't)
if ($WaitForMongo -eq "true" -or $WaitForMongo -eq "$true" -or $WaitForMongo -eq "1") {
    Write-ServiceLog "Waiting for MongoDB service to be 'Running'..."
    $MaxRetries = 12 # 2 minutes
    $RetryCount = 0
    while ($RetryCount -lt $MaxRetries) {
        $MongoService = Get-Service -Name "MongoDB" -ErrorAction SilentlyContinue
        if ($MongoService -and $MongoService.Status -eq "Running") {
            Write-ServiceLog "MongoDB is Running. Proceeding..."
            break
        }
        $RetryCount++
        Write-ServiceLog "MongoDB not ready (Attempt $RetryCount/$MaxRetries). Sleeping 10s..."
        Start-Sleep 10
    }
} else {
    Write-ServiceLog "Skipping MongoDB wait (WaitForMongo=$WaitForMongo)."
}

# 5. Execute command in the foreground; the service host owns the process tree.
# Using Start-Process -Wait (not `&` with `*>`/`2>&1`) because PowerShell's own
# stream redirection re-encodes native stdout/stderr as UTF-16 and wraps stderr
# lines in ErrorRecord objects (misreported as errors even on clean exit).
# Start-Process's -RedirectStandardOutput/-Error write the child's raw bytes
# directly, same as scripts/start.ps1 already does for the non-service path.
Set-Location -Path $WorkingDir
Write-ServiceLog "Executing: $Command $CommandArgs"

try {
    $OutputLog = Join-Path $Root ("logs\" + $Component.ToLower() + "_service.log")
    $ErrorLog = Join-Path $Root ("logs\" + $Component.ToLower() + "_service.err.log")
    Write-ServiceLog "Redirecting output to: $OutputLog"

    $StartArgs = @{
        FilePath = $Command
        WorkingDirectory = $WorkingDir
        NoNewWindow = $true
        Wait = $true
        PassThru = $true
        RedirectStandardOutput = $OutputLog
        RedirectStandardError = $ErrorLog
    }
    if ($CommandArgs) {
        $StartArgs.ArgumentList = $CommandArgs.Split(" ", [System.StringSplitOptions]::RemoveEmptyEntries)
    }

    $proc = Start-Process @StartArgs
    Write-ServiceLog "Process execution finished. Exit code: $($proc.ExitCode)"
}
catch {
    Write-ServiceLog "ERROR: Failed to start process: $($_.Exception.Message)"
    exit 1
}
