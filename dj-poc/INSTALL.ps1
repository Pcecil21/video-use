param([switch]$WarmModel)

$ErrorActionPreference = 'Stop'
foreach ($dependency in ('uv', 'ffmpeg', 'ffprobe')) {
    if (-not (Get-Command $dependency -CommandType Application -ErrorAction SilentlyContinue)) {
        throw "$dependency must be available on PATH before running this installer."
    }
}

$appRoot = Join-Path $env:LOCALAPPDATA 'dj-poc'
$toolRoot = Join-Path $appRoot 'tools'
$environment = Join-Path $appRoot 'venv'
$python = Join-Path $environment 'Scripts/python.exe'
$rubberBandVersion = 'rubberband-4.0.0'
$rubberBandRelativePath = "$rubberBandVersion/rubberband-4.0.0-gpl-executable-windows/rubberband-r3.exe"
$rubberBand = Join-Path $toolRoot $rubberBandRelativePath

if ($env:DJ_POC_RUBBERBAND -and -not (Test-Path -LiteralPath $env:DJ_POC_RUBBERBAND -PathType Leaf)) {
    throw 'DJ_POC_RUBBERBAND must point to a native Rubber Band executable.'
}
if (
    -not $env:DJ_POC_RUBBERBAND -and
    -not (Test-Path -LiteralPath $rubberBand -PathType Leaf)
) {
    [void][IO.Directory]::CreateDirectory($toolRoot)
    $archive = Join-Path $toolRoot "$rubberBandVersion.zip"
    $expectedHash = 'f2d47fc64dbb42f6cc62edf7933ac4fa89d8f0ef8b9cf97b6afc263a7fe05644'
    if (-not (Test-Path -LiteralPath $archive -PathType Leaf)) {
        $download = "$archive.$PID.part"
        try {
            $url = 'https://breakfastquay.com/files/releases/rubberband-4.0.0-gpl-executable-windows.zip'
            Invoke-WebRequest -Uri $url -OutFile $download -TimeoutSec 90
            if ((Get-FileHash -LiteralPath $download -Algorithm SHA256).Hash -ne $expectedHash) {
                throw 'The downloaded Rubber Band archive did not match the pinned SHA-256.'
            }
            [IO.File]::Move($download, $archive)
        } finally {
            if (Test-Path -LiteralPath $download -PathType Leaf) {
                Remove-Item -LiteralPath $download
            }
        }
    }
    if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne $expectedHash) {
        throw "The Rubber Band archive at '$archive' did not match the pinned SHA-256."
    }
    Expand-Archive -LiteralPath $archive -DestinationPath (Join-Path $toolRoot $rubberBandVersion) -Force
    if (-not (Test-Path -LiteralPath $rubberBand -PathType Leaf)) {
        throw 'Rubber Band R3 was missing from the extracted archive.'
    }
}

[void][IO.Directory]::CreateDirectory($appRoot)
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    & uv venv --python 3.12 $environment
    if ($LASTEXITCODE -ne 0) { throw 'Could not create the DJ prototype Python environment.' }
}
& uv pip install --python $python --torch-backend cpu -r (Join-Path $PSScriptRoot 'requirements.txt')
if ($LASTEXITCODE -ne 0) { throw 'Could not install the DJ prototype Python dependencies.' }

$previousPython = $env:DJ_POC_PYTHON
try {
    $env:DJ_POC_PYTHON = $python
    $launcher = Join-Path $PSScriptRoot 'blend.ps1'
    & $launcher --doctor
    if ($LASTEXITCODE -ne 0) { throw 'The DJ prototype dependency checks failed.' }
    if ($WarmModel) {
        & $launcher --warm-model
        if ($LASTEXITCODE -ne 0) { throw 'Could not prepare the Beat This model checkpoint.' }
    }
} finally {
    $env:DJ_POC_PYTHON = $previousPython
}
