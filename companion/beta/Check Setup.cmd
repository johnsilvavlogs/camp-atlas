@echo off
setlocal
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0companion\beta\Run-CampAtlas.ps1" -Mode Check %*
set "atlas_result=%errorlevel%"
if not defined CAMP_ATLAS_NONINTERACTIVE pause
exit /b %atlas_result%
