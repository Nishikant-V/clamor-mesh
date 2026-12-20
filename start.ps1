#Requires -Version 5.1
<#
.SYNOPSIS
    Starts the CLAMOR MESH FastAPI backend and React frontend in separate
    PowerShell windows so both logs remain visible.
#>

$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$backendDir = Join-Path $root 'portal-end\backend'
$frontendDir = Join-Path $root 'portal-end\responder-portal'

if (-not (Test-Path -LiteralPath $backendDir -PathType Container)) {
    throw "Backend directory not found: $backendDir"
}
if (-not (Test-Path -LiteralPath $frontendDir -PathType Container)) {
    throw "Frontend directory not found: $frontendDir"
}

$backendUrl = 'http://127.0.0.1:8000'
$frontendPort = if ($env:PORTAL_PORT) { $env:PORTAL_PORT.Trim() } else { '80' }
$frontendUrl = if ($frontendPort -eq '80') { 'http://localhost' } else { "http://localhost:$frontendPort" }

$backendWindow = @"
Set-Location -LiteralPath '$backendDir'
`$Host.UI.RawUI.WindowTitle = 'CLAMOR MESH - FastAPI Backend'

# Prefer the backend virtual environment while still running 'python -m fastapi dev'.
`$venvPython = Join-Path (Get-Location) 'venv\Scripts\python.exe'
if (Test-Path -LiteralPath `$venvPython -PathType Leaf) {
    `$env:Path = (Split-Path -Parent `$venvPython) + ';' + `$env:Path
}

& python -m fastapi dev
`$exitCode = `$LASTEXITCODE
Write-Host ''
Write-Host "Backend stopped (exit code `$exitCode). Press Enter to close this window."
[void](Read-Host)
exit `$exitCode
"@

$frontendWindow = @"
Set-Location -LiteralPath '$frontendDir'
`$Host.UI.RawUI.WindowTitle = 'CLAMOR MESH - React Frontend'

& npm run dev
`$exitCode = `$LASTEXITCODE
Write-Host ''
Write-Host "Frontend stopped (exit code `$exitCode). Press Enter to close this window."
[void](Read-Host)
exit `$exitCode
"@

function ConvertTo-EncodedPowerShellCommand {
    param([Parameter(Mandatory = $true)][string]$Command)
    return [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($Command))
}

Write-Host ''
Write-Host 'Starting CLAMOR MESH...'
Write-Host "  Backend:  $backendUrl  (API docs: $backendUrl/docs)"
Write-Host "  Frontend: $frontendUrl"
Write-Host ''

$backendArgs = @(
    '-NoLogo', '-NoExit', '-NoProfile', '-ExecutionPolicy', 'Bypass',
    '-EncodedCommand', (ConvertTo-EncodedPowerShellCommand $backendWindow)
)
$frontendArgs = @(
    '-NoLogo', '-NoExit', '-NoProfile', '-ExecutionPolicy', 'Bypass',
    '-EncodedCommand', (ConvertTo-EncodedPowerShellCommand $frontendWindow)
)

Start-Process -FilePath 'powershell.exe' -ArgumentList $backendArgs | Out-Null
Start-Process -FilePath 'powershell.exe' -ArgumentList $frontendArgs | Out-Null

Write-Host 'Opened separate PowerShell windows for the backend and frontend.'
Write-Host 'Keep those windows open to view live logs.'
