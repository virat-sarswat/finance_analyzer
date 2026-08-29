# uninstall_services.ps1 - Finance Analyzer Windows Service Uninstaller
# RUN AS ADMINISTRATOR

$ErrorActionPreference = "Stop"
$ServiceNamePrefix = "FinanceAnalyzer_"

$currentPrincipal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-Not $currentPrincipal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Error "Please run this script as an Administrator."
    exit 1
}

Write-Host "--- Finance Analyzer Windows Service Uninstaller ---" -ForegroundColor Cyan

$services = Get-Service -Name "$($ServiceNamePrefix)*" -ErrorAction SilentlyContinue

if (-Not $services) {
    Write-Host "No Finance Analyzer services found to uninstall." -ForegroundColor Yellow
    exit 0
}

foreach ($service in $services) {
    Write-Host "Removing $($service.Name) ($($service.DisplayName))..." -ForegroundColor Yellow

    if ($service.Status -ne 'Stopped') {
        Write-Host "Stopping service..."
        Stop-Service -Name $service.Name -Force -ErrorAction SilentlyContinue
    }

    & sc.exe delete $service.Name | Out-Null

    Write-Host "Successfully removed $($service.Name)." -ForegroundColor Green
}

Write-Host "`nAll Finance Analyzer services uninstalled successfully." -ForegroundColor Green
