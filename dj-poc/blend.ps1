$ErrorActionPreference = 'Stop'
$python = $env:DJ_POC_PYTHON
if (-not $python) {
    $python = Join-Path $env:LOCALAPPDATA 'dj-poc/venv/Scripts/python.exe'
}
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "Python is missing at '$python'. Run '$PSScriptRoot/INSTALL.ps1' or set DJ_POC_PYTHON to a Python 3.12 executable."
}

$previousRubberBand = $env:DJ_POC_RUBBERBAND
$rubberBandPath = 'tools/rubberband-4.0.0/rubberband-4.0.0-gpl-executable-windows/rubberband-r3.exe'
try {
    if (-not $previousRubberBand) {
        $candidate = Join-Path (Join-Path $env:LOCALAPPDATA 'dj-poc') $rubberBandPath
        if (Test-Path -LiteralPath $candidate -PathType Leaf) {
            $env:DJ_POC_RUBBERBAND = $candidate
        }
        if (-not $env:DJ_POC_RUBBERBAND) {
            $command = Get-Command rubberband-r3.exe,rubberband.exe -CommandType Application -ErrorAction SilentlyContinue |
                Select-Object -First 1
            if ($command) {
                $env:DJ_POC_RUBBERBAND = $command.Source
            }
        }
    }
    & $python (Join-Path $PSScriptRoot 'dj_blend.py') @args
    $code = $LASTEXITCODE
} finally {
    $env:DJ_POC_RUBBERBAND = $previousRubberBand
}
exit $code
