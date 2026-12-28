# Starts n8n locally (no Docker) for the HR Assistant workflows. See automation\README.md, section 3.
# n8n is installed in %LOCALAPPDATA%\HR-Assistant\n8n (npm install n8n@1) and keeps its data
# (workflows, credentials, owner account) in %LOCALAPPDATA%\HR-Assistant\n8n-data.
# Settings come from automation\.env (N8N_ENCRYPTION_KEY) and the app's .env (DATA_SOURCE).
# Close the window (or press Ctrl+C) to stop n8n.
# Any arguments are passed to n8n (default: start), e.g. run_n8n.bat import:workflow --input=...
[string[]]$N8nArgs = if ($args.Count) { $args } else { "start" }

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

function Read-EnvFile([string]$path) {
    $values = @{}
    if (Test-Path $path) {
        foreach ($line in Get-Content $path -Encoding UTF8) {
            if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$') {
                $values[$Matches[1]] = $Matches[2].Trim('"').Trim("'")
            }
        }
    }
    return $values
}

$app = Read-EnvFile (Join-Path $root ".env")
$cfg = Read-EnvFile (Join-Path $root "automation\.env")

$base = Join-Path $env:LOCALAPPDATA "HR-Assistant"
$n8nHome = if ($cfg["N8N_HOME"]) { $cfg["N8N_HOME"] } else { Join-Path $base "n8n" }
$n8n = Join-Path $n8nHome "node_modules\.bin\n8n.cmd"
if (-not (Test-Path $n8n)) {
    Write-Host "n8n is not installed. Install it once with:" -ForegroundColor Yellow
    Write-Host "  mkdir `"$n8nHome`"; cd `"$n8nHome`"; npm install n8n@1"
    exit 1
}
if (-not $cfg["N8N_ENCRYPTION_KEY"]) {
    Write-Host "Set N8N_ENCRYPTION_KEY in automation\.env (copy automation\.env.example)." -ForegroundColor Yellow
    exit 1
}

$mode = if ($app["DATA_SOURCE"] -eq "api") { "live" } else { "demo" }
$apiPort = if ($app["AUTOMATION_API_PORT"]) { $app["AUTOMATION_API_PORT"] } else { "8765" }

$env:N8N_USER_FOLDER = if ($cfg["N8N_USER_FOLDER"]) { $cfg["N8N_USER_FOLDER"] } else { Join-Path $base "n8n-data" }
$env:N8N_ENCRYPTION_KEY = $cfg["N8N_ENCRYPTION_KEY"]
$env:N8N_LISTEN_ADDRESS = "127.0.0.1"
$env:N8N_PORT = "5678"
$env:N8N_HOST = "localhost"
$env:N8N_PROTOCOL = "http"
$env:WEBHOOK_URL = "http://localhost:5678/"
$env:N8N_SECURE_COOKIE = "false"
$env:GENERIC_TIMEZONE = "Asia/Colombo"
$env:TZ = "Asia/Colombo"
$env:N8N_DIAGNOSTICS_ENABLED = "false"
$env:N8N_PERSONALIZATION_ENABLED = "false"
$env:N8N_VERSION_NOTIFICATIONS_ENABLED = "false"
$env:N8N_PUBLIC_API_DISABLED = "false"
$env:N8N_RUNNERS_ENABLED = "true"
$env:N8N_BLOCK_ENV_ACCESS_IN_NODE = "false"
$env:EXECUTIONS_DATA_PRUNE = "true"
$env:EXECUTIONS_DATA_MAX_AGE = "336"
# Used by the HR Assistant workflows (no secrets: those are n8n credentials).
$env:HR_ASSISTANT_API_URL = "http://127.0.0.1:$apiPort"
$env:HR_ASSISTANT_DATA_MODE = $mode
$env:HR_NOTIFY_FROM = if ($cfg["HR_NOTIFY_FROM"]) { $cfg["HR_NOTIFY_FROM"] } else { "hr-automation@example.com" }

$Host.UI.RawUI.WindowTitle = "HR Assistant - n8n ($mode data, close to stop)"
Write-Host "n8n for the HR Assistant ($mode data) - http://localhost:5678"
& $n8n @N8nArgs
