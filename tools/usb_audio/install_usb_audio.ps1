# Install the 32-channel MPC USB audio add-in on an MPC over SSH.
# Usage (Windows PowerShell, OpenSSH client):
#   .\install_usb_audio.ps1 -MpcHost <mpc-ip>            (install files + persistent drop-in, no restart)
#   .\install_usb_audio.ps1 -MpcHost <mpc-ip> -Restart   (also restart the MPC app to activate now)
# Files are staged as .new then moved; old files are kept as *.prev.
param(
    [Parameter(Mandatory = $true)][string]$MpcHost,
    [string]$User = "root",
    [switch]$Restart
)
$ErrorActionPreference = "Stop"
$src = $PSScriptRoot
$files = @("libmpc_usb32.so", "usbaudio.conf", "launch.sh", "install_remote.sh")
foreach ($f in $files) {
    if (-not (Test-Path (Join-Path $src $f))) { throw "Missing $f next to this script." }
}
if (-not (Get-Command ssh -ErrorAction SilentlyContinue)) { throw "OpenSSH client (ssh/scp) not found." }
$target = "$User@$MpcHost"
$sshOpt = @("-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new", "-o", "ConnectTimeout=10")
function Invoke-Remote([string]$cmd) {
    & ssh @sshOpt $target $cmd
    if ($LASTEXITCODE -ne 0) { throw "ssh command failed: $cmd" }
}
Invoke-Remote "mkdir -p /data/mpc-addins/usb32"
foreach ($f in @("libmpc_usb32.so", "usbaudio.conf", "launch.sh")) {
    & scp @sshOpt (Join-Path $src $f) "${target}:/data/mpc-addins/usb32/$f.new"
    if ($LASTEXITCODE -ne 0) { throw "scp failed: $f" }
}
$dropin = "[Service]`nExecStart=`nExecStart=/bin/sh /data/mpc-addins/usb32/launch.sh`n"
$tmp = Join-Path ([System.IO.Path]::GetTempPath()) "mpc_usb_dropin_$PID.conf"
try {
    [System.IO.File]::WriteAllText($tmp, $dropin, (New-Object System.Text.ASCIIEncoding))
    & scp @sshOpt $tmp "${target}:/data/mpc-addins/usb32/91-mpc-usb-audio.conf.new"
    if ($LASTEXITCODE -ne 0) { throw "scp failed: drop-in" }
    & scp @sshOpt (Join-Path $src "install_remote.sh") "${target}:/tmp/mpc_usb_install.sh"
    if ($LASTEXITCODE -ne 0) { throw "scp failed: install_remote.sh" }
} finally {
    Remove-Item -Force $tmp -ErrorAction SilentlyContinue
}
Invoke-Remote "sh /tmp/mpc_usb_install.sh; rm -f /tmp/mpc_usb_install.sh"
if ($Restart) {
    Invoke-Remote "systemctl reset-failed acvs 2>/dev/null || true; systemctl restart acvs; sleep 2; systemctl is-active acvs"
    Write-Host "MPC app restarted. The gadget enumerates as USB32P3; reattach the MPC USB audio device in Windows if it does not come back by itself."
} else {
    Write-Host "Installed without restarting the MPC app (the running session is unchanged)."
    Write-Host "Run again with -Restart to activate now, or restart/reboot the MPC later."
}
