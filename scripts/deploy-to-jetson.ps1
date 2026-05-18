param(
    [string]$HostAlias = "jetson-orin",
    [string]$RemoteDir = "~/vechicle-counting-yolo",
    [string]$SshConfig = "$env:USERPROFILE\.ssh\config"
)

$ErrorActionPreference = "Stop"

$repoRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
$archiveName = "vechicle-counting-yolo-deploy.tar.gz"
$archivePath = Join-Path $env:TEMP $archiveName
$remoteArchive = "/tmp/$archiveName"

Push-Location $repoRoot
try {
    if (Test-Path $archivePath) {
        Remove-Item $archivePath -Force
    }

    $tarArgs = @(
        "--exclude=.git",
        "--exclude=.venv",
        "--exclude=env",
        "--exclude=.cache",
        "--exclude=__pycache__",
        "--exclude=runs",
        "--exclude=inference/output",
        "--exclude=web/uploads",
        "--exclude=web/outputs",
        "--exclude=input_preview.mp4",
        "-czf",
        $archivePath,
        "."
    )

    Write-Host "Packing project from $repoRoot ..."
    tar @tarArgs

    Write-Host "Uploading archive to $HostAlias ..."
    scp -F $SshConfig $archivePath "${HostAlias}:$remoteArchive"

    $remoteCommand = "mkdir -p $RemoteDir && tar -xzf $remoteArchive -C $RemoteDir && rm -f $remoteArchive"
    Write-Host "Extracting archive into $RemoteDir on Jetson ..."
    ssh -F $SshConfig $HostAlias $remoteCommand

    Write-Host "Deploy complete: ${HostAlias}:$RemoteDir"
}
finally {
    Pop-Location
    if (Test-Path $archivePath) {
        Remove-Item $archivePath -Force
    }
}
