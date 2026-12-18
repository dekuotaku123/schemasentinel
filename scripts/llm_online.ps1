<#
.SYNOPSIS
  Makes this laptop's Ollama model available to the hosted SchemaSentinel. Close the window (or press Ctrl+C) to take it offline.
.DESCRIPTION
  1. checks that Ollama is running locally
  2. publishes the password-checking gateway (scripts\llm_gateway.py, 127.0.0.1:11500) over HTTPS with Tailscale Funnel;
     Ollama itself is never published
  3. runs the gateway until you stop it, then removes the Funnel again
  The hosted app only sends requests while the LLM switch on its /admin page is ON.
  Needs: Tailscale installed and logged in (Funnel enabled for this machine), SS_LLM_GATEWAY_TOKEN in .env.
#>
[CmdletBinding()]
param([int]$Port = 0)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $PSScriptRoot
$envFile = Join-Path $root '.env'
$python = Join-Path $root 'backend\.venv\Scripts\python.exe'
$ts = @("$env:ProgramFiles\Tailscale\tailscale.exe", (Get-Command tailscale -ErrorAction SilentlyContinue | Select-Object -Expand Source -ErrorAction SilentlyContinue)) |
      Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1

if (-not (Test-Path $python)) { throw 'backend\.venv is missing: run scripts\demo.ps1 once first.' }
if (-not $ts) { throw 'Tailscale is not installed (winget install Tailscale.Tailscale), or not on PATH.' }
$cfg = @{}
foreach ($line in Get-Content $envFile) { if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$' -and -not $line.TrimStart().StartsWith('#')) { $cfg[$Matches[1]] = $Matches[2] } }
if (-not $cfg['SS_LLM_GATEWAY_TOKEN'] -or $cfg['SS_LLM_GATEWAY_TOKEN'].Length -lt 24) { throw 'SS_LLM_GATEWAY_TOKEN (24+ characters) is missing from .env' }
if ($Port -eq 0) { $Port = if ($cfg['SS_LLM_GATEWAY_PORT']) { [int]$cfg['SS_LLM_GATEWAY_PORT'] } else { 11500 } }

try { Invoke-RestMethod 'http://127.0.0.1:11434/api/tags' -TimeoutSec 3 | Out-Null }
catch { throw 'Ollama is not running on this laptop. Start the Ollama app (or run: ollama serve) and try again.' }

Write-Host '==> Publishing the gateway with Tailscale Funnel' -ForegroundColor Cyan
& $ts funnel --bg $Port
if ($LASTEXITCODE -ne 0) { throw 'tailscale funnel failed. If it printed a link, open it to enable Funnel for this machine, then run this script again.' }
$dns = (& $ts status --json | ConvertFrom-Json).Self.DNSName.TrimEnd('.')
Write-Host ''
Write-Host "LLM online at https://$dns  (set this as OLLAMA_BASE_URL on the hosted app)" -ForegroundColor Green
Write-Host 'Turn the LLM switch ON at <your app>/admin. Press Ctrl+C here to go offline.' -ForegroundColor Green
Write-Host ''
$env:SS_LLM_GATEWAY_PORT = "$Port"
try { & $python (Join-Path $PSScriptRoot 'llm_gateway.py') }
finally {
    & $ts funnel --https=443 off 2>$null | Out-Null
    Write-Host 'Funnel removed: the laptop model is offline.' -ForegroundColor Yellow
}
