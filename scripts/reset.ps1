<#
.SYNOPSIS
  Resets SchemaSentinel's OWN data (analyses, findings, reports) by running its Alembic downgrade/upgrade. It never touches any other
  database, never drops a database, and never runs anything against your projects' databases.
.DESCRIPTION
  Asks you to type RESET unless -Force is given. Refuses non-local hosts and databases whose name does not start with 'schemasentinel'
  (the Python tool enforces this as well). -RemoveDatabaseVolume additionally deletes the Docker volume of SchemaSentinel's own
  PostgreSQL (docker compose down -v) after a second confirmation.
#>
[CmdletBinding()]
param(
    [switch]$Force,
    [switch]$RemoveDatabaseVolume
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$python = Join-Path $root 'backend\.venv\Scripts\python.exe'
if (-not (Test-Path $python)) { throw 'backend\.venv not found. Run scripts\demo.ps1 first.' }
if (-not (Test-Path (Join-Path $root '.env'))) { throw '.env not found. Nothing to reset.' }

if (-not $Force) {
    Write-Host 'This deletes every analysis, finding and report stored by SchemaSentinel.' -ForegroundColor Yellow
    $answer = Read-Host 'Type RESET to continue'
    if ($answer -cne 'RESET') { Write-Host 'Cancelled.'; exit 1 }
}

if ($RemoveDatabaseVolume) {
    if (-not $Force) {
        $answer = Read-Host 'This also DELETES the Docker volume holding SchemaSentinel''s database. Type DELETE VOLUME to continue'
        if ($answer -cne 'DELETE VOLUME') { Write-Host 'Cancelled.'; exit 1 }
    }
    & docker compose --env-file (Join-Path $root '.env') down -v
    if ($LASTEXITCODE -ne 0) { throw 'docker compose down -v failed' }
    Write-Host 'Database volume removed. Run scripts\demo.ps1 to recreate it.' -ForegroundColor Green
    exit 0
}

& $python -m app.database.reset --yes
if ($LASTEXITCODE -ne 0) { throw "reset failed with exit code $LASTEXITCODE (see the message above)" }
& $python -m app.database.seed
Write-Host 'SchemaSentinel data has been reset.' -ForegroundColor Green
