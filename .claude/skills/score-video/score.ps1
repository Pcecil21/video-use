$ErrorActionPreference = 'Stop'
$python = Join-Path $PSScriptRoot '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    throw 'Run setup.ps1 from the score-video skill directory first.'
}
& $python (Join-Path $PSScriptRoot 'scripts/score.py') @args
exit $LASTEXITCODE
