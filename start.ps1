$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -LiteralPath $ProjectRoot

$VenvDir = Join-Path $ProjectRoot ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
$Requirements = Join-Path $ProjectRoot "requirements.txt"

function Install-Dependencies {
    if (Get-Command uv -ErrorAction SilentlyContinue) {
        & uv pip install --python $VenvPython -r $Requirements
    }
    else {
        & $VenvPython -m pip install -r $Requirements
    }
    if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed." }
}

if (-not (Test-Path -LiteralPath $VenvPython)) {
    if (Get-Command uv -ErrorAction SilentlyContinue) {
        & uv venv $VenvDir --python 3.11
    }
    else {
        & python -m venv $VenvDir
    }
    if ($LASTEXITCODE -ne 0) { throw "Virtual environment creation failed." }
    Install-Dependencies
}
else {
    & $VenvPython -c "import fastapi, uvicorn, pydantic_settings, yaml" 2>$null
    if ($LASTEXITCODE -ne 0) {
        Install-Dependencies
    }
}

$CliHelp = & $VenvPython -m app.cli --help 2>&1 | Out-String
if ($CliHelp -match "init-db") {
    & $VenvPython -m app.cli init-db
    if ($LASTEXITCODE -ne 0) { throw "Database initialization failed." }
}

& $VenvPython -m app
exit $LASTEXITCODE
