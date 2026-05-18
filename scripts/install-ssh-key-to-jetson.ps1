param(
    [string]$HostAlias = "jetson-orin",
    [string]$SshConfig = "$env:USERPROFILE\.ssh\config",
    [string]$PublicKey = "$env:USERPROFILE\.ssh\id_ed25519.pub"
)

$ErrorActionPreference = "Stop"

if (!(Test-Path $PublicKey)) {
    throw "Public key not found: $PublicKey"
}

$key = (Get-Content -Raw $PublicKey).Trim()
$escapedKey = $key.Replace("'", "'\''")
$remoteCommand = "mkdir -p ~/.ssh && chmod 700 ~/.ssh && touch ~/.ssh/authorized_keys && (grep -qxF '$escapedKey' ~/.ssh/authorized_keys || printf '%s\n' '$escapedKey' >> ~/.ssh/authorized_keys) && chmod 600 ~/.ssh/authorized_keys"

Write-Host "Installing SSH public key on $HostAlias ..."
Write-Host "When prompted, enter the Jetson password."
ssh -F $SshConfig $HostAlias $remoteCommand
Write-Host "Done. Test with: ssh $HostAlias"
