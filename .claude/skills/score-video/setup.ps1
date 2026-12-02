$ErrorActionPreference = 'Stop'
$venv = Join-Path $PSScriptRoot '.venv'
$python = Join-Path $venv 'Scripts/python.exe'
$requirements = Join-Path $PSScriptRoot 'requirements.txt'
foreach ($tool in @('ffmpeg', 'ffprobe')) {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { throw "Install FFmpeg for Windows and add $tool to PATH." }
}
if (Get-Command uv -ErrorAction SilentlyContinue) {
    if (-not (Test-Path -LiteralPath $python)) {
        & uv venv --python 3.12 $venv
        if ($LASTEXITCODE) { exit $LASTEXITCODE }
    }
    & uv pip install --python $python -r $requirements
} else {
    if (-not (Test-Path -LiteralPath $python)) {
        & py -3.12 -m venv $venv
        if ($LASTEXITCODE) { exit $LASTEXITCODE }
    }
    & $python -m pip install -r $requirements
}
if ($LASTEXITCODE) { exit $LASTEXITCODE }
& $python (Join-Path $PSScriptRoot 'scripts/score.py') doctor
exit $LASTEXITCODE
