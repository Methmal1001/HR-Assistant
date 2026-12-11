# Creates "HR AI Assistant" shortcuts on the Desktop and in the Start menu.
# Run once:  powershell -ExecutionPolicy Bypass -File scripts\create_desktop_shortcut.ps1
$root = Split-Path -Parent $PSScriptRoot
$icon = Join-Path $root "assets\images\app.ico"
if (-not (Test-Path $icon)) { & (Join-Path $root ".venv\Scripts\python.exe") (Join-Path $PSScriptRoot "make_icon.py") }

$shell = New-Object -ComObject WScript.Shell
$targets = @(
    [Environment]::GetFolderPath("Desktop"),
    (Join-Path ([Environment]::GetFolderPath("Programs")) "")
)
foreach ($dir in $targets) {
    $lnk = $shell.CreateShortcut((Join-Path $dir "HR AI Assistant.lnk"))
    $lnk.TargetPath       = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
    $lnk.Arguments        = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$root\scripts\launch_desktop.ps1`""
    $lnk.WorkingDirectory = $root
    $lnk.IconLocation     = "$icon,0"
    $lnk.Description      = "HR AI Assistant (local, Ollama llama3.1:8b)"
    $lnk.WindowStyle      = 7   # minimised
    $lnk.Save()
    Write-Host "Shortcut created: $(Join-Path $dir 'HR AI Assistant.lnk')"
}
