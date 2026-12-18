<#
.SYNOPSIS
  Starts SchemaSentinel with the bundled synthetic demo repository.
.DESCRIPTION
  1. creates .env (random database password) if it does not exist
  2. starts SchemaSentinel's own PostgreSQL with Docker Compose (skipped with -SkipDatabase, e.g. if DATABASE_URL points at your own server)
  3. creates backend\.venv and installs the backend on first run
  4. builds the UI on first run
  5. applies SchemaSentinel's own schema migrations, registers the demo repository
  6. runs the API (which also serves the UI) in this window; press Ctrl+C to stop
  Nothing is downloaded except Python/npm packages and the PostgreSQL image. No Ollama model is ever pulled.
.PARAMETER Mode
  deterministic (default; needs no language model) or live (needs Ollama with the configured model installed).
#>
[CmdletBinding()]
param(
    [ValidateSet('deterministic', 'live')][string]$Mode = 'deterministic',
    [switch]$SkipDatabase,
    [switch]$SkipFrontendBuild,
    [switch]$NoBrowser
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$envFile = Join-Path $root '.env'

function New-RandomSecret([int]$length = 32) {
    $chars = ([char[]]'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789')
    $bytes = New-Object byte[] $length
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    -join ($bytes | ForEach-Object { $chars[$_ % $chars.Length] })
}
function Step([string]$text) { Write-Host "==> $text" -ForegroundColor Cyan }
function Run([string]$exe, [string[]]$arguments) {
    & $exe @arguments
    if ($LASTEXITCODE -ne 0) { throw "$exe $($arguments -join ' ') failed with exit code $LASTEXITCODE" }
}

# 1. .env -----------------------------------------------------------------------------------------------------------------
if (-not (Test-Path $envFile)) {
    Step 'Creating .env with a random database password'
    $secret = New-RandomSecret
    $text = Get-Content (Join-Path $root '.env.example') -Raw
    $text = $text.Replace('CHANGE_ME_generate_a_random_value', $secret)
    Set-Content -Path $envFile -Value $text -Encoding UTF8
}
$cfg = @{}
foreach ($line in Get-Content $envFile) {
    if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$' -and -not $line.TrimStart().StartsWith('#')) { $cfg[$Matches[1]] = $Matches[2] }
}
if ($cfg['POSTGRES_PASSWORD'] -like 'CHANGE_ME*') { throw 'POSTGRES_PASSWORD in .env is still the placeholder. Set a real value (or delete .env and run this script again).' }
$hostName = if ($cfg['API_HOST']) { $cfg['API_HOST'] } else { '127.0.0.1' }
$port = if ($cfg['API_PORT']) { $cfg['API_PORT'] } else { '8000' }

# 2. application database ----------------------------------------------------------------------------------------------
if (-not $SkipDatabase) {
    Step 'Starting SchemaSentinel''s PostgreSQL (docker compose)'
    Run 'docker' @('compose', '--env-file', $envFile, 'up', '-d', '--wait', 'db')
}

# 3. backend ---------------------------------------------------------------------------------------------------------------
$venv = Join-Path $root 'backend\.venv'
$python = Join-Path $venv 'Scripts\python.exe'
if (-not (Test-Path $python)) {
    Step 'Creating the Python virtual environment and installing the backend'
    if (Get-Command py -ErrorAction SilentlyContinue) { Run 'py' @('-3.12', '-m', 'venv', $venv) } else { Run 'python' @('-m', 'venv', $venv) }
    Run $python @('-m', 'pip', 'install', '--upgrade', 'pip')
    Run $python @('-m', 'pip', 'install', '-e', (Join-Path $root 'backend'))
}

# 4. frontend --------------------------------------------------------------------------------------------------------------
$dist = Join-Path $root 'frontend\dist\index.html'
if (-not $SkipFrontendBuild -and -not (Test-Path $dist)) {
    Step 'Building the UI'
    Push-Location (Join-Path $root 'frontend')
    try { Run 'npm' @('ci'); Run 'npm' @('run', 'build') } finally { Pop-Location }
}

# 5. database schema + demo repository -------------------------------------------------------------------------------------
$env:AGENT_MODE = $Mode
Step "Applying SchemaSentinel's database migrations"
Run $python @('-m', 'app.database.init')
Run $python @('-m', 'app.database.seed')

# 6. run ---------------------------------------------------------------------------------------------------------------------
$url = "http://${hostName}:$port"
Write-Host ''
Write-Host "SchemaSentinel is starting in $Mode mode: $url" -ForegroundColor Green
if ($Mode -eq 'live') { Write-Host "Live mode needs Ollama with model '$($cfg['OLLAMA_MODEL'])'. If it is unavailable the run stops with LLM_UNAVAILABLE; it never falls back silently." -ForegroundColor Yellow }
Write-Host 'Demo: New analysis -> repository path = the demo-repository folder, baseline = demo-repository\schema\baseline.sql,'
Write-Host '      migration = one of demo-repository\scenarios\NN_*\ (see docs\DEMO_GUIDE.md). Press Ctrl+C to stop.'
Write-Host ''
if (-not $NoBrowser) { Start-Process $url }
Run $python @('-m', 'uvicorn', 'app.main:app_factory', '--factory', '--host', $hostName, '--port', $port)
