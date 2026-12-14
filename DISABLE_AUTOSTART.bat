@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoProfile -Command ^
  "Unregister-ScheduledTask -TaskName 'BTCExpansionRadarV1' -Confirm:$false -ErrorAction SilentlyContinue;" ^
  "$f = Join-Path ([Environment]::GetFolderPath('Startup')) 'BTCExpansionRadarV1.lnk';" ^
  "if (Test-Path -LiteralPath $f) { Remove-Item -LiteralPath $f };" ^
  "Write-Host 'Autostart disabled for BTCExpansionRadarV1.'"
pause
