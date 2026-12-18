<#
.SYNOPSIS
  Checks that this computer can run SchemaSentinel. Read-only: installs nothing, downloads nothing, changes no settings.
.DESCRIPTION
  Required for the deterministic analysis: Python 3.12+, Node 20+ (to build the UI), PostgreSQL for SchemaSentinel's own data (via Docker
  or any PostgreSQL you point DATABASE_URL at) and PostgreSQL server binaries OR Docker for the sandbox.
  Optional: Ollama + the configured model for live mode. The model is never pulled by this script (run `ollama pull qwen3.5:4b` yourself).
  Exit code 0 = every required item passed, 1 = something required is missing.
#>
[CmdletBinding()]
param()
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Continue'

$script:failed = 0
function Show([string]$level, [string]$name, [string]$detail) {
    $color = switch ($level) { 'PASS' { 'Green' } 'WARN' { 'Yellow' } 'FAIL' { 'Red' } default { 'Gray' } }
    Write-Host ("[{0}] {1,-28} {2}" -f $level, $name, $detail) -ForegroundColor $color
    if ($level -eq 'FAIL') { $script:failed++ }
}
function Find-Command([string]$name) { Get-Command $name -ErrorAction SilentlyContinue | Select-Object -First 1 }

$root = Split-Path -Parent $PSScriptRoot
$envFile = Join-Path $root '.env'
$cfg = @{}
if (Test-Path $envFile) {
    foreach ($line in Get-Content $envFile) {
        if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$' -and -not $line.TrimStart().StartsWith('#')) { $cfg[$Matches[1]] = $Matches[2] }
    }
}
function Cfg([string]$key, [string]$default) { if ($cfg.ContainsKey($key) -and $cfg[$key]) { $cfg[$key] } else { $default } }

Write-Host "SchemaSentinel environment check ($root)`n"

# --- PowerShell / OS -------------------------------------------------------------------------------------------------
Show 'INFO' 'PowerShell' ("$($PSVersionTable.PSVersion) on " + [System.Environment]::OSVersion.VersionString)

# --- Python 3.12+ ----------------------------------------------------------------------------------------------------
$py = $null
foreach ($cand in @(@('py', '-3.12'), @('python'), @('python3'))) {
    $exe = Find-Command $cand[0]
    if ($exe) {
        $v = & $cand[0] @($cand | Select-Object -Skip 1) --version 2>&1
        if ("$v" -match 'Python (\d+)\.(\d+)') { if ([int]$Matches[1] -gt 3 -or ([int]$Matches[1] -eq 3 -and [int]$Matches[2] -ge 12)) { $py = "$v"; break } }
    }
}
if ($py) { Show 'PASS' 'Python >= 3.12' $py } else { Show 'FAIL' 'Python >= 3.12' 'not found (install Python 3.12 or newer and make it available as `python` or `py -3.12`)' }

$venvPy = Join-Path $root 'backend\.venv\Scripts\python.exe'
if (Test-Path $venvPy) { Show 'PASS' 'backend virtualenv' $venvPy } else { Show 'WARN' 'backend virtualenv' 'not created yet (scripts/demo.ps1 creates it)' }

# --- Node ------------------------------------------------------------------------------------------------------------
$node = Find-Command 'node'
if ($node) {
    $nv = (& node --version) -replace '^v', ''
    if ([int]($nv.Split('.')[0]) -ge 20) { Show 'PASS' 'Node >= 20' "v$nv" } else { Show 'FAIL' 'Node >= 20' "v$nv is too old" }
} else { Show 'FAIL' 'Node >= 20' 'not found (needed once to build the UI)' }
if (Find-Command 'npm') { Show 'PASS' 'npm' ((& npm --version) | Select-Object -First 1) } else { Show 'FAIL' 'npm' 'not found' }
$dist = Join-Path $root 'frontend\dist\index.html'
if (Test-Path $dist) { Show 'PASS' 'built UI' 'frontend\dist exists' } else { Show 'WARN' 'built UI' 'not built yet (scripts/demo.ps1 builds it)' }

# --- Docker ----------------------------------------------------------------------------------------------------------
$dockerOk = $false
if (Find-Command 'docker') {
    $null = & docker info --format '{{.ServerVersion}}' 2>$null
    if ($LASTEXITCODE -eq 0) { $dockerOk = $true; Show 'PASS' 'Docker daemon' 'reachable' }
    else { Show 'WARN' 'Docker daemon' 'CLI found but the daemon is not running (start Docker Desktop)' }
} else { Show 'WARN' 'Docker' 'not found (optional if you provide PostgreSQL yourself and use the local sandbox backend)' }

# --- PostgreSQL server binaries for the local sandbox ----------------------------------------------------------------
$binDir = Cfg 'SS_PG_BIN_DIR' ''
$initdb = $null
if ($binDir -and (Test-Path (Join-Path $binDir 'initdb.exe'))) { $initdb = Join-Path $binDir 'initdb.exe' }
if (-not $initdb) { $c = Find-Command 'initdb'; if ($c) { $initdb = $c.Source } }
if (-not $initdb) {
    $hit = Get-ChildItem 'C:\Program Files\PostgreSQL' -Directory -ErrorAction SilentlyContinue | Sort-Object Name -Descending |
        ForEach-Object { Join-Path $_.FullName 'bin\initdb.exe' } | Where-Object { Test-Path $_ } | Select-Object -First 1
    if ($hit) { $initdb = $hit }
}
if ($initdb) { Show 'PASS' 'PostgreSQL binaries' "$initdb (set SS_PG_BIN_DIR to its folder if it is not on PATH)" }
elseif ($dockerOk) { Show 'WARN' 'PostgreSQL binaries' 'not found; use SS_SANDBOX_BACKEND=docker (the Docker sandbox backend is implemented but was not verified by the author)' }
else { Show 'FAIL' 'Sandbox backend' 'neither PostgreSQL server binaries nor a running Docker daemon were found, so migrations cannot be executed in a sandbox' }

# --- application database ---------------------------------------------------------------------------------------------
if (Test-Path $envFile) { Show 'PASS' '.env' 'found' } else { Show 'WARN' '.env' 'missing (scripts/demo.ps1 creates it with a random database password)' }
$pgPort = [int](Cfg 'POSTGRES_PORT' '5432')
$busy = $null
try { $busy = Get-NetTCPConnection -LocalPort $pgPort -State Listen -ErrorAction Stop } catch { }
if ($busy) { Show 'INFO' "port $pgPort" 'in use (fine if it is SchemaSentinel''s database; otherwise change POSTGRES_PORT)' } else { Show 'PASS' "port $pgPort" 'free' }
$apiPort = [int](Cfg 'API_PORT' '8000')
$busy = $null
try { $busy = Get-NetTCPConnection -LocalPort $apiPort -State Listen -ErrorAction Stop } catch { }
if ($busy) { Show 'WARN' "port $apiPort" 'already in use (change API_PORT or stop the other program)' } else { Show 'PASS' "port $apiPort" 'free' }

# --- Ollama (optional) -----------------------------------------------------------------------------------------------
$base = (Cfg 'OLLAMA_BASE_URL' 'http://127.0.0.1:11434').TrimEnd('/')
$model = Cfg 'OLLAMA_MODEL' 'qwen3.5:4b'
if (Find-Command 'ollama') { Show 'PASS' 'Ollama CLI' 'found' } else { Show 'WARN' 'Ollama CLI' 'not found (only needed for live mode)' }
try {
    $tags = Invoke-RestMethod -Uri "$base/api/tags" -TimeoutSec 3
    $names = @($tags.models | ForEach-Object { $_.name })
    if ($names -contains $model -or $names -contains "$model`:latest") { Show 'PASS' "Ollama model $model" 'installed' }
    else { Show 'WARN' "Ollama model $model" "not installed. Install it yourself with: ollama pull $model" }
} catch { Show 'WARN' 'Ollama server' "not reachable at $base (live mode will report LLM_UNAVAILABLE; deterministic mode does not need it)" }

Write-Host ''
if ($script:failed -gt 0) { Write-Host "$($script:failed) required item(s) missing." -ForegroundColor Red; exit 1 }
Write-Host 'All required items are present.' -ForegroundColor Green
exit 0
