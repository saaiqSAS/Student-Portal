@echo off
setlocal
set "PORTAL_HOME=%~dp0.."
set "PORTAL_DATA_DIR=%~dp0..\data"
if not exist "%PORTAL_DATA_DIR%" (
  echo There is no portal data folder. Nothing to reset.
  pause
  exit /b 0
)
echo This permanently deletes accounts, student records, programs, progress,
echo branding, the secret key, and backups under:
echo %PORTAL_DATA_DIR%
echo The application files will remain. If the background service is installed it will be stopped first.
set "RESET_CONFIRM="
set /p "RESET_CONFIRM=Type RESET DATA (10 characters) to permanently delete portal data: "
if /i not "%RESET_CONFIRM%"=="RESET DATA" (
  echo Reset cancelled. No files were deleted.
  pause
  exit /b 1
)
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; $root=(Resolve-Path -LiteralPath $env:PORTAL_HOME).Path; $target=(Resolve-Path -LiteralPath $env:PORTAL_DATA_DIR).Path; $expected=[IO.Path]::GetFullPath((Join-Path $root 'data')); if (-not [string]::Equals($target.TrimEnd('\'), $expected.TrimEnd('\'), [StringComparison]::OrdinalIgnoreCase)) { throw 'Safety check failed: unexpected data folder.' }; if ($target -eq $root -or $target.Length -le $root.Length) { throw 'Safety check failed: refusing to delete app files.' }; $svc=Get-Service -Name 'SaaiqSASStudentPortal' -ErrorAction SilentlyContinue; if ($null -ne $svc -and $svc.Status -ne 'Stopped') { Stop-Service -Name 'SaaiqSASStudentPortal' -Force -ErrorAction SilentlyContinue; $svc.WaitForStatus('Stopped', [TimeSpan]::FromSeconds(25)) }; Remove-Item -LiteralPath $target -Recurse -Force; Write-Output 'Reset complete. Configure the portal and start it again.'"
if errorlevel 1 (
  echo Reset failed. Ensure the server is stopped and retry.
  pause
  exit /b 1
)
pause
