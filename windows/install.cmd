@echo off
rem FreeCallRecorder installer for Windows: double-click this file, or run install.cmd in a
rem terminal. It starts install.ps1 with -ExecutionPolicy Bypass, so Windows' default
rem Restricted policy does not block it. Arguments pass through: install.cmd -CI
setlocal
set "PS=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
rem a 32-bit cmd sees the 32-bit PowerShell in System32; Sysnative is the real 64-bit one
if exist "%SystemRoot%\Sysnative\WindowsPowerShell\v1.0\powershell.exe" set "PS=%SystemRoot%\Sysnative\WindowsPowerShell\v1.0\powershell.exe"
"%PS%" -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
set "RC=%ERRORLEVEL%"
rem Started by a double-click, the window would close before anyone could read the result:
rem then (and only then -- never in CI) wait for a key. No labels or goto in this file, so it
rem also runs correctly with LF line endings (a zip download keeps the repo's LF).
if not defined CI echo "%CMDCMDLINE%" | "%SystemRoot%\System32\find.exe" /i "%~nx0" >nul && pause
exit /b %RC%
