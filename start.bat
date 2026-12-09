@echo off
setlocal
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel% equ 0 (
  py -3 -m binwalkui.launcher %*
  exit /b %errorlevel%
)
where python >nul 2>nul
if %errorlevel% equ 0 (
  python -m binwalkui.launcher %*
  exit /b %errorlevel%
)
echo BinwalkUI requires Python 3.9 or newer. Install Python and try again.
exit /b 1
