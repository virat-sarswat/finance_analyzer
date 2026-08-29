# Starts the backend (uvicorn, port 8010) and frontend (vite, port 5173) as
# standalone background processes -- independent of any Claude Code session,
# so they stay up until stop.ps1 (or a machine restart) stops them.

$root = Split-Path -Parent $PSScriptRoot
$logDir = Join-Path $root "logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

$backendPidFile = Join-Path $logDir ".backend.pid"
$frontendPidFile = Join-Path $logDir ".frontend.pid"

function Test-Running($pidFile) {
    if (-not (Test-Path $pidFile)) { return $false }
    $procId = Get-Content $pidFile -ErrorAction SilentlyContinue
    if (-not $procId) { return $false }
    return $null -ne (Get-Process -Id $procId -ErrorAction SilentlyContinue)
}

if (Test-Running $backendPidFile) {
    Write-Host "Backend already running (PID $(Get-Content $backendPidFile))."
} else {
    $venvPython = Join-Path $root "venv\Scripts\python.exe"
    $backend = Start-Process -FilePath $venvPython `
        -ArgumentList "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", "8010" `
        -WorkingDirectory $root `
        -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $logDir "backend_standalone.log") `
        -RedirectStandardError (Join-Path $logDir "backend_standalone.err.log") `
        -PassThru
    $backend.Id | Out-File -FilePath $backendPidFile -Encoding ascii
    Write-Host "Backend started (PID $($backend.Id)) -- http://127.0.0.1:8010"
}

if (Test-Running $frontendPidFile) {
    Write-Host "Frontend already running (PID $(Get-Content $frontendPidFile))."
} else {
    $viteJs = Join-Path $root "frontend\node_modules\vite\bin\vite.js"
    $frontend = Start-Process -FilePath "node" `
        -ArgumentList "`"$viteJs`"", "--host" `
        -WorkingDirectory (Join-Path $root "frontend") `
        -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $logDir "frontend_standalone.log") `
        -RedirectStandardError (Join-Path $logDir "frontend_standalone.err.log") `
        -PassThru
    $frontend.Id | Out-File -FilePath $frontendPidFile -Encoding ascii
    Write-Host "Frontend started (PID $($frontend.Id)) -- http://127.0.0.1:5173"
}

Write-Host ""
Write-Host "Run scripts\stop.ps1 to shut both down."
