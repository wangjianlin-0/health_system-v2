@echo off
setlocal
set "ECG_CNN_BACKEND=auto"
powershell.exe -NoLogo -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0start_pc.ps1" %*
exit /b %ERRORLEVEL%
