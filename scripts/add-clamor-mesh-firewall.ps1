# Run this in an elevated (Administrator) PowerShell window once.
# Allows phones on the Clamor Mesh AP to reach the React portal (port 80,
# http://help), the optional Vite dev port (5173), and FastAPI (8000)
# through the laptop's Clamor Mesh IP.
#requires -RunAsAdministrator

$rules = @(
    @{ Name = "Clamor Mesh Portal (TCP 80)";    Port = 80 },
    @{ Name = "Clamor Mesh Frontend (TCP 5173)"; Port = 5173 },
    @{ Name = "Clamor Mesh Backend (TCP 8000)";  Port = 8000 }
)

foreach ($rule in $rules) {
    $existing = Get-NetFirewallRule -DisplayName $rule.Name -ErrorAction SilentlyContinue
    if ($existing) {
        Write-Host "Rule already exists: $($rule.Name)"
        continue
    }
    New-NetFirewallRule `
        -DisplayName $rule.Name `
        -Direction Inbound `
        -Action Allow `
        -Protocol TCP `
        -LocalPort $rule.Port `
        -Profile Any | Out-Null
    Write-Host "Added inbound rule: $($rule.Name)"
}

Write-Host "Done. Windows Firewall now allows TCP 80, 5173 and 8000 on all profiles."
