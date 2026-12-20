# Run this in an elevated (Administrator) PowerShell window once.
# Allows phones on the Clamor Mesh AP (or the same LAN) to reach the React
# portal on http://help/ (port 80) and the FastAPI backend on port 8000 through
# the laptop's active LAN IP. Minimum inbound rules only; never disable Windows
# Firewall. No Vite dev-port rule is needed because the default portal port is 80.
#requires -RunAsAdministrator

$rules = @(
    @{ Name = "Clamor Mesh Portal (TCP 80)";    Port = 80 },
    @{ Name = "Clamor Mesh Backend (TCP 8000)"; Port = 8000 }
)

foreach ($rule in $rules) {
    $existing = Get-NetFirewallRule -DisplayName $rule.Name -ErrorAction SilentlyContinue
    if ($existing) {
        if ($existing.Enabled -ne "True" -or $existing.Action -ne "Allow") {
            Enable-NetFirewallRule -DisplayName $rule.Name
            Write-Host "Enabled existing inbound rule: $($rule.Name)"
        } else {
            Write-Host "Rule already exists: $($rule.Name)"
        }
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

Write-Host "Done. Windows Firewall now allows inbound TCP 80 and 8000 on all profiles."
