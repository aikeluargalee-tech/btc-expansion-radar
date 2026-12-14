@echo off
setlocal
cd /d "%~dp0"
set "REPO_DIR=%~dp0"
if "%REPO_DIR:~-1%"=="\" set "REPO_DIR=%REPO_DIR:~0,-1%"
powershell.exe -NoProfile -Command ^
  "$ErrorActionPreference='Stop';" ^
  "$exe = Join-Path $env:REPO_DIR '.venv\Scripts\pythonw.exe';" ^
  "try {" ^
  "  $action = New-ScheduledTaskAction -Execute $exe -Argument 'radar.py' -WorkingDirectory $env:REPO_DIR;" ^
  "  $trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME;" ^
  "  $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit (New-TimeSpan -Seconds 0);" ^
  "  Register-ScheduledTask -TaskName 'BTCExpansionRadarV1' -Action $action -Trigger $trigger -Settings $settings -Description 'Independent BTCUSDT smoke alarm radar' -Force | Out-Null;" ^
  "  Write-Host 'Scheduled Task BTCExpansionRadarV1 registered (silent logon autostart + auto-restart).'" ^
  "} catch {" ^
  "  $f = Join-Path ([Environment]::GetFolderPath('Startup')) 'BTCExpansionRadarV1.lnk';" ^
  "  $s = (New-Object -ComObject WScript.Shell).CreateShortcut($f);" ^
  "  $s.TargetPath = $exe; $s.Arguments = 'radar.py'; $s.WorkingDirectory = $env:REPO_DIR; $s.WindowStyle = 7; $s.Save();" ^
  "  Write-Host ('ScheduledTask fallback: created Startup shortcut at ' + $f)" ^
  "}"
pause
