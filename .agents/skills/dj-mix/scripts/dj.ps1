$ErrorActionPreference = 'Stop'
$python = $env:DJ_MIX_PYTHON
if (-not $python) {
    $python = Join-Path $env:LOCALAPPDATA 'dj-mix/venv/Scripts/python.exe'
}
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw 'DJ Mix needs its Python environment. Run this skill''s setup.ps1 first.'
}
& $python (Join-Path $PSScriptRoot 'dj_mix.py') @args
exit $LASTEXITCODE
