# Desktop launcher for the HR AI Assistant.
# Starts the Streamlit server (if it is not already running) in a minimised window,
# waits until it is ready, then opens the app in its own browser window.
# Closing the minimised "HR AI Assistant - server" window stops the app.

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$url  = "http://localhost:8501"
$py   = Join-Path $root ".venv\Scripts\python.exe"

Add-Type -AssemblyName PresentationFramework
function Show-Error($msg) {
    [System.Windows.MessageBox]::Show($msg, "HR AI Assistant", "OK", "Error") | Out-Null
}

function Test-App {
    try { (Invoke-WebRequest "$url/_stcore/health" -UseBasicParsing -TimeoutSec 2).Content -eq "ok" }
    catch { $false }
}

if (-not (Test-App)) {
    if (-not (Test-Path $py)) {
        # First run on this PC: run.ps1 creates the environment and installs packages.
        Start-Process powershell -WorkingDirectory $root -ArgumentList @(
            "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", (Join-Path $root "run.ps1"))
        exit
    }

    $serverCmd = "`$Host.UI.RawUI.WindowTitle = 'HR AI Assistant - server (close to stop)'; " +
                 "& '$py' -m streamlit run app.py --server.headless true"
    Start-Process powershell -WorkingDirectory $root -WindowStyle Minimized -ArgumentList @(
        "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", $serverCmd)

    $deadline = (Get-Date).AddSeconds(90)
    while (-not (Test-App)) {
        if ((Get-Date) -gt $deadline) {
            Show-Error "The HR AI Assistant did not start within 90 seconds.`nOpen the minimised server window to see what went wrong."
            exit 1
        }
        Start-Sleep -Milliseconds 700
    }
}

# Open as an app-style window in Edge (no tabs or address bar); fall back to the default browser.
$edge = @(
    "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe",
    "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1

if ($edge) {
    Start-Process $edge -ArgumentList "--app=$url", "--window-size=1440,960"
} else {
    Start-Process $url
}
