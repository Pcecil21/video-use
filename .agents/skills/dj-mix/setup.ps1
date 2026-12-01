param([switch]$WarmModels)

$ErrorActionPreference = 'Stop'
$root = Join-Path $env:LOCALAPPDATA 'dj-mix'
$toolRoot = Join-Path $root 'tools'
[void][IO.Directory]::CreateDirectory($toolRoot)

function Install-Archive {
    param([string]$Name, [string]$Uri, [string]$Sha256, [string]$Executable)

    $destination = Join-Path $toolRoot $Name
    if (Test-Path -LiteralPath (Join-Path $destination $Executable) -PathType Leaf) {
        return
    }
    $archive = Join-Path $toolRoot "$Name.zip"
    if (-not (Test-Path -LiteralPath $archive -PathType Leaf)) {
        $download = "$archive.$PID.part"
        Invoke-WebRequest -Uri $Uri -OutFile $download -TimeoutSec 90
        if ((Get-FileHash -LiteralPath $download -Algorithm SHA256).Hash -ne $Sha256) {
            throw "$Name download did not match the pinned SHA-256."
        }
        [IO.File]::Move($download, $archive)
    }
    if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne $Sha256) {
        throw "$Name archive did not match the pinned SHA-256."
    }
    Expand-Archive -LiteralPath $archive -DestinationPath $destination -Force
    if (-not (Test-Path -LiteralPath (Join-Path $destination $Executable) -PathType Leaf)) {
        throw "$Name executable is missing from the extracted archive."
    }
}

Install-Archive -Name 'rubberband-4.0.0' -Uri 'https://breakfastquay.com/files/releases/rubberband-4.0.0-gpl-executable-windows.zip' -Sha256 'f2d47fc64dbb42f6cc62edf7933ac4fa89d8f0ef8b9cf97b6afc263a7fe05644' -Executable 'rubberband-4.0.0-gpl-executable-windows/rubberband-r3.exe'
Install-Archive -Name 'csound-6.18.1' -Uri 'https://github.com/csound/csound/releases/download/6.18.1/Csound-6.18.1-windows-x64-binaries.zip' -Sha256 'bd499ac6f476d98c6ae951a8fbfda365e594ef34bcf480c5a273281df940c220' -Executable 'build/Release/csound.exe'

$uv = Get-Command uv -ErrorAction Stop
$environment = Join-Path $root 'venv'
$python = Join-Path $environment 'Scripts/python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    & $uv.Source venv --python 3.12 $environment
    if ($LASTEXITCODE -ne 0) { throw 'Could not create the DJ Mix Python environment.' }
}
& $uv.Source pip install --python $python --torch-backend cpu -r (Join-Path $PSScriptRoot 'requirements.txt')
if ($LASTEXITCODE -ne 0) { throw 'Could not install DJ Mix Python dependencies.' }
& $python (Join-Path $PSScriptRoot 'scripts/dj_mix.py') doctor
if ($LASTEXITCODE -ne 0) {
    throw 'DJ Mix dependency checks failed. See references/windows.md.'
}
if ($WarmModels) {
    & $python (Join-Path $PSScriptRoot 'scripts/dj_mix.py') warm-models
    if ($LASTEXITCODE -ne 0) { throw 'Could not prepare local model checkpoints.' }
}
