# Remove the 32-channel MPC USB audio add-in drop-in (restores the stock USB audio add-in).
# Usage: .\uninstall_usb_audio.ps1 -MpcHost <mpc-ip> [-Restart]
param(
    [Parameter(Mandatory = $true)][string]$MpcHost,
    [string]$User = "root",
    [switch]$Restart
)
$ErrorActionPreference = "Stop"
$src = $PSScriptRoot
if (-not (Get-Command ssh -ErrorAction SilentlyContinue)) { throw "OpenSSH client (ssh/scp) not found." }
$target = "$User@$MpcHost"
$sshOpt = @("-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new", "-o", "ConnectTimeout=10")
function Invoke-Remote([string]$cmd) {
    & ssh @sshOpt $target $cmd
    if ($LASTEXITCODE -ne 0) { throw "ssh command failed: $cmd" }
}
if (-not (Test-Path (Join-Path $src "uninstall_remote.sh"))) { throw "Missing uninstall_remote.sh next to this script." }
& scp @sshOpt (Join-Path $src "uninstall_remote.sh") "${target}:/tmp/mpc_usb_uninstall.sh"
if ($LASTEXITCODE -ne 0) { throw "scp failed: uninstall_remote.sh" }
Invoke-Remote "sh /tmp/mpc_usb_uninstall.sh; rm -f /tmp/mpc_usb_uninstall.sh"
if ($Restart) {
    Invoke-Remote "systemctl reset-failed acvs 2>/dev/null || true; systemctl restart acvs; sleep 2; systemctl is-active acvs"
    Write-Host "MPC app restarted with the stock USB audio configuration."
} else {
    Write-Host "Removed (no restart). The current session is unchanged until the MPC app restarts."
}
Write-Host "Files under /data/mpc-addins/usb32 are left in place; delete that folder if you no longer need them."
