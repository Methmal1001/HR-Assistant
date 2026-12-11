@echo off
rem Double-click to start the HR AI Assistant. Use "run.bat test" to run the tests.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run.ps1" %*
pause
