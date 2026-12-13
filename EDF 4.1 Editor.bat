@echo off
setlocal
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 (
  python launcher.py EDF41 %*
) else (
  py -3 launcher.py EDF41 %*
)
if errorlevel 1 pause
