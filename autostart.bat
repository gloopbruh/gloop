@echo off
REM One-time setup: start Gloop automatically when Windows starts (minimized), then start it now.
set "TARGET=%~dp0start.bat"
set "WD=%~dp0"
set "LINK=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\Gloop.lnk"
powershell -NoProfile -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:LINK); $s.TargetPath=$env:TARGET; $s.WorkingDirectory=$env:WD; $s.WindowStyle=7; $s.Save()"
if exist "%LINK%" (echo Gloop will now start by itself every time this PC starts.) else (echo Could not create the startup shortcut.)
start "Gloop" "%TARGET%"
