#Requires -Version 5.1
<#
.SYNOPSIS
    Starts the CLAMOR MESH FastAPI backend and React frontend bound to all LAN
    interfaces, and prints the actual active IPv4 URLs for phones/responders.
#>

$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$launcher = Join-Path $root 'scripts\start-clamor-mesh-apps.ps1'
if (-not (Test-Path -LiteralPath $launcher -PathType Leaf)) {
    throw "Startup script not found: $launcher"
}

& $launcher @args
exit $LASTEXITCODE
