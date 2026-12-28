@echo off
rem Starts the HR Assistant automation API that n8n workflows call (see automation\README.md).
rem Needs AUTOMATION_API_TOKEN in .env. Close this window (or press Ctrl+C) to stop it.
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo The virtual environment is missing. Run run.bat once first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m services.automation_api
pause
