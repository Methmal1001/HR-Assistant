@echo off
rem Starts n8n locally (no Docker) for the HR Assistant workflows - see automation\README.md.
rem Close this window (or press Ctrl+C) to stop n8n.
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\run_n8n.ps1" %*
pause
