# Stops whatever start.ps1 started. Falls back to killing whatever is
# listening on 8010/5173 if the PID file is missing or stale (e.g. the
# process was started some other way).

$root = Split-Path -Parent $PSScriptRoot
$logDir = Join-Path $root "logs"
$backendPidFile = Join-Path $logDir ".backend.pid"
$frontendPidFile = Join-Path $logDir ".frontend.pid"

function Stop-ByPidFile($pidFile, $label) {
    if (Test-Path $pidFile) {
        $procId = Get-Content $pidFile -ErrorAction SilentlyContinue
        if ($procId -and (Get-Process -Id $procId -ErrorAction SilentlyContinue)) {
            Stop-Process -Id $procId -Force
            Write-Host "$label stopped (PID $procId)."
        }
        Remove-Item $pidFile -ErrorAction SilentlyContinue
        return $true
    }
    return $false
}

function Stop-ByPort($port, $label) {
    $conns = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
    if (-not $conns) {
        Write-Host "$label not running."
        return
    }
    foreach ($conn in $conns) {
        Stop-Process -Id $conn.OwningProcess -Force -ErrorAction SilentlyContinue
        Write-Host "$label stopped (PID $($conn.OwningProcess), found via port $port)."
    }
}

if (-not (Stop-ByPidFile $backendPidFile "Backend")) { Stop-ByPort 8010 "Backend" }
if (-not (Stop-ByPidFile $frontendPidFile "Frontend")) { Stop-ByPort 5173 "Frontend" }
