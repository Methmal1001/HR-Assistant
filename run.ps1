# One-click launcher for the HR AI Assistant (Windows PowerShell).
# Usage:  .\run.ps1          -> start the app
#         .\run.ps1 test     -> run the test suite
param([string]$Mode = "app")

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

# 1. Create the virtual environment and install dependencies on first run.
if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "Creating virtual environment..." -ForegroundColor Cyan
    py -3.12 -m venv .venv
    .\.venv\Scripts\python.exe -m pip install --upgrade pip
    .\.venv\Scripts\python.exe -m pip install -r requirements.txt
}
$py = ".\.venv\Scripts\python.exe"

# 2. Create sample data if it is missing.
if (-not (Test-Path "data\employees.json")) {
    Write-Host "Generating sample data..." -ForegroundColor Cyan
    & $py scripts\generate_sample_data.py
}

# 3. Check Ollama (the app still runs without it, using data-only answers).
try {
    $tags = Invoke-RestMethod -Uri "http://localhost:11434/api/tags" -TimeoutSec 3
    if ($tags.models.name -contains "llama3.1:8b") {
        Write-Host "Ollama is running and llama3.1:8b is available." -ForegroundColor Green
    } else {
        Write-Host "Ollama is running but llama3.1:8b was not found. Run: ollama pull llama3.1:8b" -ForegroundColor Yellow
    }
} catch {
    Write-Host "Ollama is not reachable at http://localhost:11434 - start Ollama for AI answers." -ForegroundColor Yellow
}

# 4. Run.
if ($Mode -eq "test") {
    & $py -m pytest
} else {
    Write-Host "Starting HR AI Assistant at http://localhost:8501 (Ctrl+C to stop)" -ForegroundColor Cyan
    & $py -m streamlit run app.py
}
