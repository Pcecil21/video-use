$ErrorActionPreference = 'Stop'
$python = $env:DJ_POC_PYTHON
if (-not $python) {
    $python = Join-Path $env:LOCALAPPDATA 'dj-poc/venv/Scripts/python.exe'
}
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "Python is missing at '$python'. Run '$PSScriptRoot/INSTALL.ps1' first."
}

$previousRubberBand = $env:DJ_POC_RUBBERBAND
try {
    if (-not $previousRubberBand) {
        $relative = 'dj-poc/tools/rubberband-4.0.0/rubberband-4.0.0-gpl-executable-windows/rubberband-r3.exe'
        $bundled = Join-Path $env:LOCALAPPDATA $relative
        if (Test-Path -LiteralPath $bundled -PathType Leaf) {
            $env:DJ_POC_RUBBERBAND = $bundled
        } else {
            $onPath = Get-Command rubberband-r3.exe,rubberband.exe -CommandType Application -ErrorAction SilentlyContinue |
                Select-Object -First 1
            if ($onPath) { $env:DJ_POC_RUBBERBAND = $onPath.Source }
        }
    }
    & $python (Join-Path $PSScriptRoot 'stem_blend.py') @args
    $code = $LASTEXITCODE
} finally {
    $env:DJ_POC_RUBBERBAND = $previousRubberBand
}
exit $code
