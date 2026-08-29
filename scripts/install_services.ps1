# install_services.ps1 - Finance Analyzer Windows Service Installer / Manager
# RUN AS ADMINISTRATOR
#
# Installs two Windows services (Automatic startup, no login required) that run
# the same dev servers you'd otherwise start by hand: uvicorn --reload on 8010,
# vite dev on 5173. Mirrors the pattern used by the sibling "paisa" project's
# server/scripts/install_services.ps1 (generic compiled service host + a
# PowerShell wrapper that sets up an environment sane enough for npm/python
# under LocalSystem).
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File .\scripts\install_services.ps1
#   powershell -ExecutionPolicy Bypass -File .\scripts\install_services.ps1 -Service Frontend -Action Restart
#   powershell -ExecutionPolicy Bypass -File .\scripts\install_services.ps1 -Service Backend -Action Stop

[CmdletBinding()]
param(
    [Parameter(Mandatory=$false, Position=0)]
    [string]$Service,

    [Parameter(Mandatory=$false, Position=1)]
    [ValidateSet("Install", "Uninstall", "Start", "Stop", "Restart")]
    [string]$Action = "Install"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$ScriptsPath = Join-Path $Root "scripts"
$WrapperPath = Join-Path $ScriptsPath "service_wrapper.ps1"
$VenvPython = Join-Path $Root "venv\Scripts\python.exe"
$CSharpSource = Join-Path $ScriptsPath "FinanceAnalyzerService.cs"
$ServiceExe = Join-Path $ScriptsPath "FinanceAnalyzerService.exe"
$NpmCmd = "C:\Program Files\nodejs\npm.cmd"

New-Item -ItemType Directory -Force -Path (Join-Path $Root "logs") | Out-Null

# 1. Administrator check
$currentPrincipal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-Not $currentPrincipal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host "CRITICAL ERROR: You MUST run this script from an ADMINISTRATOR PowerShell terminal." -ForegroundColor Red
    exit 1
}

Write-Host "--- Finance Analyzer Windows Service Manager ---" -ForegroundColor Cyan
Write-Host "Action: $Action" -ForegroundColor Yellow
if ($Service) {
    Write-Host "Target Service: $Service" -ForegroundColor Yellow
} else {
    Write-Host "Target Service: ALL Services" -ForegroundColor Yellow
}
Write-Host ""

# 2. Compile native service wrapper (only on Install)
if ($Action -eq "Install") {
    # Stop any already-running instance first -- the EXE file is locked while its
    # process is alive, so compiling over it in place would otherwise fail silently
    # (csc.exe's non-zero exit code isn't a terminating error PowerShell would catch).
    Get-Service "FinanceAnalyzer_*" -ErrorAction SilentlyContinue | Where-Object { $_.Status -ne "Stopped" } | ForEach-Object {
        Write-Host "Stopping $($_.Name) before recompiling service host..." -ForegroundColor Yellow
        Stop-Service -Name $_.Name -Force -ErrorAction SilentlyContinue
    }
    Start-Sleep -Seconds 1

    Write-Host "Compiling Native Service Wrapper..." -ForegroundColor Yellow
    $CscPath = "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
    if (-Not (Test-Path $CscPath)) {
        $CscPath = "C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe"
    }
    if (-Not (Test-Path $CscPath)) {
        Write-Host "  [FAIL] .NET Compiler (csc.exe) not found. Cannot create native services." -ForegroundColor Red
        exit 1
    }

    & $CscPath /out:"$ServiceExe" /target:exe /reference:System.ServiceProcess.dll "$CSharpSource" | Out-Null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "  [FAIL] Compilation failed (csc.exe exit code $LASTEXITCODE). Aborting -- not touching existing services." -ForegroundColor Red
        exit 1
    }
    Write-Host "  [OK] Successfully compiled FinanceAnalyzerService.exe." -ForegroundColor Green
}

# Service configurations
$ServicesConfig = @(
    @{
        Name = "FinanceAnalyzer_Backend"
        DisplayName = "Finance Analyzer - Backend API"
        Description = "FastAPI backend (uvicorn --reload) for Finance Analyzer"
        Component = "Backend"
        WorkingDir = $Root
        Command = $VenvPython
        CommandArguments = "-m uvicorn backend.main:app --host 127.0.0.1 --port 8010 --reload"
        WaitForMongo = $true
        DependsOn = $null
    },
    @{
        Name = "FinanceAnalyzer_Frontend"
        DisplayName = "Finance Analyzer - Web Frontend"
        Description = "Vite dev server for Finance Analyzer's React frontend"
        Component = "Frontend"
        WorkingDir = Join-Path $Root "frontend"
        Command = $NpmCmd
        CommandArguments = "run dev -- --host --port 5173"
        WaitForMongo = $false
        DependsOn = "FinanceAnalyzer_Backend"
    }
)

# Parse single target service if requested
$Targets = @()
if ($Service) {
    $NormalizedName = if ($Service -like "FinanceAnalyzer_*") { $Service } else { "FinanceAnalyzer_$Service" }
    $Found = $ServicesConfig | Where-Object { $_.Name -eq $NormalizedName }
    if (-Not $Found) {
        Write-Host "CRITICAL ERROR: Service '$Service' (resolved to '$NormalizedName') is not defined in this script." -ForegroundColor Red
        exit 1
    }
    $Targets += $Found
} else {
    $Targets = $ServicesConfig
}

function Install-FaService($Svc) {
    $ServiceName = $Svc.Name
    Write-Host "Installing $ServiceName..." -ForegroundColor Yellow

    if (Get-Service -Name $ServiceName -ErrorAction SilentlyContinue) {
        Write-Host "  Stopping and removing old version..."
        Stop-Service -Name $ServiceName -Force -ErrorAction SilentlyContinue
        & sc.exe delete $ServiceName | Out-Null
        Start-Sleep 2
    }

    # Every token below is quoted exactly once and becomes its own argv element
    # all the way through: SCM's own BinaryPathName parsing splits these back into
    # a clean string[] for FinanceAnalyzerService.exe's Main(), which re-quotes
    # each one exactly once more when building powershell.exe's Arguments. None of
    # these values may contain a literal `"` character, or that single re-quoting
    # step would need real escaping instead of a bare wrap.
    $WrapperTokens = @(
        "-NoProfile", "-ExecutionPolicy", "Bypass",
        "-File", $WrapperPath,
        "-Component", $Svc.Component,
        "-WorkingDir", $Svc.WorkingDir,
        "-Command", $Svc.Command,
        "-CommandArgs", $Svc.CommandArguments
    )
    if ($Svc.WaitForMongo) { $WrapperTokens += @("-WaitForMongo", "true") }

    $AllTokens = @($ServiceExe, $ServiceName, "powershell.exe") + $WrapperTokens + @($Svc.WorkingDir)
    $BinaryPath = ($AllTokens | ForEach-Object { "`"$_`"" }) -join " "

    try {
        $newServiceArgs = @{
            Name        = $ServiceName
            DisplayName = $Svc.DisplayName
            Description = $Svc.Description
            BinaryPathName = $BinaryPath
            StartupType = "Automatic"
        }
        if ($Svc.DependsOn) { $newServiceArgs.DependsOn = $Svc.DependsOn }
        New-Service @newServiceArgs | Out-Null
        & sc.exe failure $ServiceName reset= 86400 actions= restart/60000/restart/60000/restart/60000 | Out-Null
        Write-Host "  [OK] Successfully installed $ServiceName." -ForegroundColor Green

        Grant-ServicePermission -ServiceName $ServiceName

        Write-Host "  Starting $ServiceName..."
        Start-Service -Name $ServiceName -ErrorAction SilentlyContinue
    }
    catch {
        Write-Host "  [FAIL] Failed to install ${ServiceName}: $($_.Exception.Message)" -ForegroundColor Red
    }
}

function Uninstall-FaService($Svc) {
    $ServiceName = $Svc.Name
    Write-Host "Uninstalling $ServiceName..." -ForegroundColor Yellow
    $serviceObj = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
    if ($serviceObj) {
        if ($serviceObj.Status -ne "Stopped") {
            Write-Host "  Stopping service..."
            Stop-Service -Name $ServiceName -Force -ErrorAction SilentlyContinue
        }
        & sc.exe delete $ServiceName | Out-Null
        Write-Host "  [OK] Successfully uninstalled $ServiceName." -ForegroundColor Green
    } else {
        Write-Host "  Service $ServiceName not found, skipping." -ForegroundColor Yellow
    }
}

function Start-FaService($Svc) {
    $ServiceName = $Svc.Name
    Write-Host "Starting $ServiceName..." -ForegroundColor Yellow
    $serviceObj = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
    if ($serviceObj) {
        if ($serviceObj.Status -ne "Running") {
            Start-Service -Name $ServiceName -ErrorAction SilentlyContinue
            Write-Host "  [OK] Start command sent to $ServiceName." -ForegroundColor Green
        } else {
            Write-Host "  Service $ServiceName is already Running." -ForegroundColor Green
        }
    } else {
        Write-Host "  [FAIL] Service $ServiceName is not installed." -ForegroundColor Red
    }
}

function Stop-FaService($Svc) {
    $ServiceName = $Svc.Name
    Write-Host "Stopping $ServiceName..." -ForegroundColor Yellow
    $serviceObj = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
    if ($serviceObj) {
        if ($serviceObj.Status -ne "Stopped") {
            Stop-Service -Name $ServiceName -Force -ErrorAction SilentlyContinue
            Write-Host "  [OK] Stop command sent to $ServiceName." -ForegroundColor Green
        } else {
            Write-Host "  Service $ServiceName is already Stopped." -ForegroundColor Green
        }
    } else {
        Write-Host "  [FAIL] Service $ServiceName is not installed." -ForegroundColor Red
    }
}

function Restart-FaService($Svc) {
    $ServiceName = $Svc.Name
    Write-Host "Restarting $ServiceName..." -ForegroundColor Yellow
    $serviceObj = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
    if ($serviceObj) {
        if ($serviceObj.Status -ne "Stopped") {
            Stop-Service -Name $ServiceName -Force -ErrorAction SilentlyContinue
        }
        Start-Service -Name $ServiceName -ErrorAction SilentlyContinue
        Write-Host "  [OK] Restart command sent to $ServiceName." -ForegroundColor Green
    } else {
        Write-Host "  [FAIL] Service $ServiceName is not installed." -ForegroundColor Red
    }
}

function Grant-ServicePermission($ServiceName) {
    $CurrentUser = [Security.Principal.WindowsIdentity]::GetCurrent()
    $UserSID = $CurrentUser.User.Value
    Write-Host "  Granting Start/Stop permissions for $ServiceName to current user ($UserSID)..."
    $CurrentSDDL = & sc.exe sdshow $ServiceName
    if ($CurrentSDDL -and $CurrentSDDL -notmatch $UserSID) {
        if ($CurrentSDDL -match "S:") {
            $NewSDDL = $CurrentSDDL.Trim() -replace "S:", "(A;;CCLCRPWP;;;$UserSID)S:"
        } else {
            $NewSDDL = $CurrentSDDL.Trim() + "(A;;CCLCRPWP;;;$UserSID)"
        }
        & sc.exe sdset $ServiceName $NewSDDL | Out-Null
    }
}

foreach ($Svc in $Targets) {
    switch ($Action) {
        "Install"   { Install-FaService $Svc }
        "Uninstall" { Uninstall-FaService $Svc }
        "Start"     { Start-FaService $Svc }
        "Stop"      { Stop-FaService $Svc }
        "Restart"   { Restart-FaService $Svc }
    }
}

Write-Host "`nService Status Summary:" -ForegroundColor Cyan
Get-Service FinanceAnalyzer_* -ErrorAction SilentlyContinue | Select-Object Name, Status, DisplayName | Format-Table -AutoSize
