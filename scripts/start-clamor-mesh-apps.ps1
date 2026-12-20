# Starts the NET0 FastAPI backend and React portal bound to all LAN interfaces
# so phones/laptops connected to the "Clamor Mesh" ESP32 AP can reach them.
# Usage (from any folder): powershell -ExecutionPolicy Bypass -File scripts\start-clamor-mesh-apps.ps1
param(
    [string]$BindAddress = "0.0.0.0",
    [int]$BackendPort = 8000,
    [int]$FrontendPort = 80
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$backendDir = Join-Path $root "portal-end\backend"
$frontendDir = Join-Path $root "portal-end\responder-portal"

$python = Join-Path $backendDir "venv\Scripts\python.exe"
if (-not (Test-Path $python)) { $python = "python" }

function Test-Listening([int]$Port) {
    return [bool](Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue)
}

if (Test-Listening $BackendPort) {
    Write-Host "Backend already listening on http://${BindAddress}:$BackendPort (not starting another)"
} else {
    Start-Process -FilePath $python `
        -ArgumentList "-m", "uvicorn", "main:app", "--host", $BindAddress, "--port", $BackendPort `
        -WorkingDirectory $backendDir
    Write-Host "Backend starting on http://${BindAddress}:$BackendPort"
}

if (Test-Listening $FrontendPort) {
    Write-Host "Portal already listening on http://${BindAddress}:$FrontendPort (not starting another)"
} else {
    Start-Process -FilePath "cmd.exe" `
        -ArgumentList "/c", "npm.cmd run dev -- --host $BindAddress --port $FrontendPort" `
        -WorkingDirectory $frontendDir
    Write-Host "Frontend (portal) starting on http://${BindAddress}:$FrontendPort"
}

Write-Host "Find the laptop IP on the Clamor Mesh adapter with: ipconfig"
Write-Host "Then open http://help/ or http://help.com/ (port 80 default; direct http://<laptop-ip>:$FrontendPort)"
