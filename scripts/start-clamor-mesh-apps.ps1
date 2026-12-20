# Starts the NET0 FastAPI backend and React portal bound to all LAN interfaces
# so phones/laptops connected to the "Clamor Mesh" ESP32 AP (or the same Wi-Fi)
# can reach them. Also prints the actual active IPv4 URLs and checks firewall
# rules without disabling the firewall or touching unknown processes.
#
# Usage (from any folder):
#   powershell -ExecutionPolicy Bypass -File scripts\start-clamor-mesh-apps.ps1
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
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) { $python = "python" }

function Get-ActiveIPv4 {
    $addresses = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object {
            $_.IPAddress -notlike "127.*" -and
            $_.IPAddress -notlike "169.254.*" -and
            $_.AddressState -eq "Preferred"
        }
    $result = @()
    foreach ($addr in $addresses) {
        $adapter = Get-NetAdapter -InterfaceIndex $addr.InterfaceIndex -ErrorAction SilentlyContinue
        if ($adapter -and $adapter.Status -eq "Up") {
            $result += [pscustomobject]@{
                Alias = $adapter.Name
                IPAddress = $addr.IPAddress
                PrefixLength = $addr.PrefixLength
                InterfaceIndex = $addr.InterfaceIndex
            }
        }
    }
    return $result
}

function Get-PrimaryLanIPv4 {
    $active = @(Get-ActiveIPv4)
    if ($active.Count -eq 0) { return $null }
    # Prefer the Clamor Mesh AP adapter when the laptop is connected to it.
    $mesh = $active | Where-Object { $_.Alias -match "Clamor" } | Select-Object -First 1
    if ($mesh) { return $mesh }
    # Otherwise prefer the adapter carrying the default route.
    $route = Get-NetRoute -DestinationPrefix "0.0.0.0/0" -ErrorAction SilentlyContinue |
        Sort-Object RouteMetric, InterfaceMetric |
        Select-Object -First 1
    if ($route) {
        $routed = $active | Where-Object { $_.InterfaceIndex -eq $route.InterfaceIndex } | Select-Object -First 1
        if ($routed) { return $routed }
    }
    return $active | Select-Object -First 1
}

function Get-PortListeners([int]$Port) {
    return @(Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue)
}

function Test-ListeningOnAllInterfaces([int]$Port) {
    $listeners = Get-PortListeners $Port
    return [bool]($listeners | Where-Object { $_.LocalAddress -in @("0.0.0.0", "::") })
}

function Get-ProcessCommandLine([int]$ProcessId) {
    try {
        $proc = Get-CimInstance Win32_Process -Filter "ProcessId = $ProcessId" -ErrorAction Stop
        return [string]$proc.CommandLine
    } catch {
        try {
            $proc = Get-WmiObject Win32_Process -Filter "ProcessId = $ProcessId" -ErrorAction Stop
            return [string]$proc.CommandLine
        } catch {
            return ""
        }
    }
}

function Test-ProjectOwnedProcess([int]$ProcessId, [string]$Kind) {
    $command = Get-ProcessCommandLine $ProcessId
    if (-not $command.Trim()) { return $false }
    $norm = $command.ToLowerInvariant()
    $backendPath = $backendDir.ToLowerInvariant()
    $frontendPath = $frontendDir.ToLowerInvariant()
    if ($Kind -eq "backend") {
        if ($norm -match "main:app" -and $norm -match "uvicorn|fastapi") { return $true }
        return ($norm -match [regex]::Escape($backendPath))
    }
    if ($norm -match [regex]::Escape($frontendPath) -and $norm -match "vite|npm") { return $true }
    return ($norm -match "responder-portal" -and $norm -match "vite|npm")
}

function Get-ProcessNameSafe([int]$ProcessId) {
    try {
        $proc = Get-Process -Id $ProcessId -ErrorAction Stop
        return $proc.ProcessName
    } catch {
        return "unknown"
    }
}

function Resolve-PortOwnership([int]$Port, [string]$Kind, [string]$DisplayName) {
    # Returns "free", "ready", "restarted-needed", or "blocked".
    $listeners = Get-PortListeners $Port
    if ($listeners.Count -eq 0) { return "free" }

    $wildcard = @($listeners | Where-Object { $_.LocalAddress -in @("0.0.0.0", "::") })
    $foreign = @()
    foreach ($listener in $listeners) {
        if (-not (Test-ProjectOwnedProcess -ProcessId $listener.OwningProcess -Kind $Kind)) {
            $foreign += $listener
        }
    }
    if ($foreign.Count -gt 0) {
        foreach ($listener in $foreign) {
            $pname = Get-ProcessNameSafe $listener.OwningProcess
            Write-Host "Port $Port is occupied by an unknown process for ${DisplayName}: PID $($listener.OwningProcess) ($pname) on $($listener.LocalAddress):$Port. Leaving it untouched." -ForegroundColor Red
        }
        return "blocked"
    }
    if ($wildcard.Count -gt 0) {
        Write-Host "$DisplayName is already listening on all interfaces for port $Port (project-owned)." -ForegroundColor DarkGray
        return "ready"
    }

    # Project-owned process bound only to loopback (for example `fastapi dev`):
    # stop only those verified project PIDs, then rebind to 0.0.0.0.
    foreach ($listener in $listeners) {
        $procId = $listener.OwningProcess
        $pname = Get-ProcessNameSafe $procId
        Write-Host "Restarting project-owned loopback-only $DisplayName (PID $procId, $pname) on port $Port to bind $BindAddress." -ForegroundColor Yellow
        try {
            Stop-Process -Id $procId -Force -ErrorAction Stop
        } catch {
            Write-Host "Could not stop project-owned $pname (PID $procId): $($_.Exception.Message)" -ForegroundColor Red
            return "blocked"
        }
    }
    for ($i = 0; $i -lt 15; $i++) {
        if ((Get-PortListeners $Port).Count -eq 0) { return "free" }
        Start-Sleep -Milliseconds 400
    }
    Write-Host "Port $Port did not become free after stopping the project-owned process." -ForegroundColor Red
    return "blocked"
}

function Wait-ListeningOnAllInterfaces([int]$Port, [int]$TimeoutSeconds = 30) {
    for ($i = 0; $i -lt $TimeoutSeconds; $i++) {
        if (Test-ListeningOnAllInterfaces $Port) { return $true }
        Start-Sleep -Seconds 1
    }
    return $false
}

function Show-FirewallStatus([int[]]$Ports) {
    $allowed = @()
    $unknown = @()
    try {
        $filters = @(Get-NetFirewallPortFilter -ErrorAction Stop)
        foreach ($port in $Ports) {
            $matching = $filters | Where-Object { [string]$_.LocalPort -eq [string]$port }
            $found = $false
            foreach ($filter in $matching) {
                $rule = $filter | Get-NetFirewallRule -ErrorAction SilentlyContinue
                if ($rule -and $rule.Enabled -eq "True" -and $rule.Direction -eq "Inbound" -and $rule.Action -eq "Allow") {
                    $found = $true
                    $allowed += "$port ($($rule.DisplayName))"
                }
            }
            if (-not $found) { $unknown += $port }
        }
    } catch {
        Write-Host "Could not read Windows Firewall rules from this shell: $($_.Exception.Message)"
        return
    }
    if ($allowed.Count -gt 0) {
        Write-Host "Windows Firewall allowed inbound rule(s) detected for TCP: $($allowed -join ', ')"
    }
    if ($unknown.Count -gt 0) {
        Write-Host "Windows Firewall does not show an enabled inbound allow rule for TCP: $($unknown -join ', ')." -ForegroundColor Yellow
        Write-Host "Run once in an elevated PowerShell (never disable the firewall):"
        Write-Host "  powershell -ExecutionPolicy Bypass -File `"$(Join-Path $PSScriptRoot 'add-clamor-mesh-firewall.ps1')`"" -ForegroundColor Yellow
    }
}

$failed = $false

$backendState = Resolve-PortOwnership -Port $BackendPort -Kind "backend" -DisplayName "FastAPI backend"
if ($backendState -eq "blocked") {
    $failed = $true
} elseif ($backendState -ne "ready") {
    Start-Process -FilePath $python `
        -ArgumentList "-m", "uvicorn", "main:app", "--host", $BindAddress, "--port", "$BackendPort" `
        -WorkingDirectory $backendDir | Out-Null
    Write-Host "Backend starting on ${BindAddress}:$BackendPort"
    if (-not (Wait-ListeningOnAllInterfaces $BackendPort)) {
        Write-Host "Backend did not start listening on ${BindAddress}:$BackendPort within 30 seconds." -ForegroundColor Red
        $failed = $true
    }
}

$frontendState = Resolve-PortOwnership -Port $FrontendPort -Kind "frontend" -DisplayName "Responder portal"
if ($frontendState -eq "blocked") {
    $failed = $true
} elseif ($frontendState -ne "ready") {
    Start-Process -FilePath "cmd.exe" `
        -ArgumentList "/c", "npm.cmd run dev -- --host $BindAddress --port $FrontendPort" `
        -WorkingDirectory $frontendDir | Out-Null
    Write-Host "Frontend (portal) starting on ${BindAddress}:$FrontendPort"
    if (-not (Wait-ListeningOnAllInterfaces $FrontendPort)) {
        Write-Host "Frontend did not start listening on ${BindAddress}:$FrontendPort within 30 seconds." -ForegroundColor Red
        $failed = $true
    }
}

# Verify the local health/root endpoints (works even when no phone is attached).
try {
    $health = Invoke-RestMethod -Uri "http://127.0.0.1:$BackendPort/api/health" -TimeoutSec 5
    Write-Host "Backend health: $($health.status)"
} catch {
    Write-Host "Backend health check failed on 127.0.0.1:$BackendPort/api/health: $($_.Exception.Message)" -ForegroundColor Yellow
}
try {
    $frontendResponse = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:$FrontendPort/" -TimeoutSec 5
    Write-Host "Portal HTTP check: $($frontendResponse.StatusCode)"
} catch {
    Write-Host "Portal HTTP check failed on 127.0.0.1:$FrontendPort/: $($_.Exception.Message)" -ForegroundColor Yellow
}

$primary = Get-PrimaryLanIPv4
$active = @(Get-ActiveIPv4)
$frontSuffix = if ($FrontendPort -eq 80) { "" } else { ":$FrontendPort" }

Write-Host ""
Write-Host "Active IPv4 interfaces:"
if ($active.Count -eq 0) {
    Write-Host "  (none active - connect the laptop to the Clamor Mesh AP or a LAN/Wi-Fi network)"
} else {
    foreach ($addr in $active) {
        $tag = if ($primary -and $addr.IPAddress -eq $primary.IPAddress) { " (primary)" } else { "" }
        Write-Host "  $($addr.Alias): $($addr.IPAddress)/$($addr.PrefixLength)$tag"
    }
}

Write-Host ""
Write-Host "Responder Portal LAN URLs:"
if ($primary) {
    Write-Host "  http://$($primary.IPAddress)$frontSuffix/   (from $($primary.Alias))"
    foreach ($addr in $active) {
        if ($primary -and $addr.IPAddress -ne $primary.IPAddress) {
            Write-Host "  http://$($addr.IPAddress)$frontSuffix/   (also reachable on $($addr.Alias))"
        }
    }
} else {
    Write-Host "  (no active LAN IPv4 detected yet)"
}
if ($FrontendPort -eq 80) {
    Write-Host "  http://help/   (captive-portal hostname; resolves to the laptop on the Clamor Mesh AP)"
} else {
    Write-Host "  http://help:$FrontendPort/   (captive-portal hostname with custom port)"
}
Write-Host "Backend API:"
if ($primary) {
    Write-Host "  http://$($primary.IPAddress):$BackendPort/   (docs: http://$($primary.IPAddress):$BackendPort/docs)"
}
Write-Host "  http://127.0.0.1:$BackendPort/   (local fallback)"
Write-Host "  Local portal fallback: http://127.0.0.1$frontSuffix/"
Write-Host ""
Write-Host "Both services bind to $BindAddress, so they follow IP changes automatically;"
Write-Host "re-run this script to print the updated active-IPv4 URLs. The portal uses relative"
Write-Host "/api through the Vite proxy, and the backend CORS regex allows private LAN origins."

Show-FirewallStatus -Ports @(@($FrontendPort, $BackendPort) | Select-Object -Unique)

if ($failed) {
    Write-Host ""
    Write-Host "One or more services could not be started on all interfaces. See messages above." -ForegroundColor Red
    exit 1
}
