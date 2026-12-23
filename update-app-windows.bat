@echo off
setlocal EnableDelayedExpansion

REM ============================================================================
REM InvoicePilot Windows Updater
REM - Downloads the latest repo ZIP from GitHub
REM - Mirrors Frontend and Backend folders (preserving node_modules, .next, __pycache__, .env)
REM - Overwrites Database\schema.sql (preserving Database\data)
REM - Deletes the downloaded ZIP and temporary extracted files afterward
REM Place this .bat file in your Invoice App root folder (next to docker-compose.yml).
REM ============================================================================

set "APP_DIR=%~dp0"
if "%APP_DIR:~-1%"=="\" set "APP_DIR=%APP_DIR:~0,-1%"

REM --- Configuration ---
set "ZIP_URL=https://github.com/SmitKumbhani/InvoicePilot/archive/refs/heads/main.zip"
REM Leave empty for a public repo. If the repo is private, paste a GitHub Personal Access Token:
set "GITHUB_TOKEN="

REM Folders to mirror completely (adds new files, updates changed files, removes deleted files)
set "SYNC_FOLDERS=Frontend Backend"

REM Specific files to overwrite from the ZIP
set "SYNC_FILES=Database\schema.sql"

set "WORK_DIR=%TEMP%\invoicepilot_update_%RANDOM%_%RANDOM%"
set "ZIP_FILE=%WORK_DIR%\repo.zip"
set "EXTRACT_DIR=%WORK_DIR%\extracted"

mkdir "%EXTRACT_DIR%" >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Could not create temp folder: "%WORK_DIR%"
  pause
  exit /b 1
)

echo [1/4] Downloading latest ZIP from GitHub...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12; " ^
  "$headers = @{}; " ^
  "if ($env:GITHUB_TOKEN) { $headers['Authorization'] = 'Bearer ' + $env:GITHUB_TOKEN }; " ^
  "Invoke-WebRequest -UseBasicParsing -Uri $env:ZIP_URL -Headers $headers -OutFile $env:ZIP_FILE"
if errorlevel 1 (
  echo [ERROR] Failed to download ZIP. Check internet connection or GITHUB_TOKEN if repo is private.
  goto :cleanup_fail
)

echo [2/4] Extracting ZIP...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "Expand-Archive -LiteralPath $env:ZIP_FILE -DestinationPath $env:EXTRACT_DIR -Force"
if errorlevel 1 (
  echo [ERROR] Failed to extract ZIP archive.
  goto :cleanup_fail
)

set "SRC_ROOT="
for /f "delims=" %%D in ('dir /b /ad "%EXTRACT_DIR%"') do (
  if not defined SRC_ROOT set "SRC_ROOT=%EXTRACT_DIR%\%%D"
)
if not defined SRC_ROOT (
  echo [ERROR] Could not find extracted repository folder inside ZIP.
  goto :cleanup_fail
)

echo [3/4] Replacing Frontend, Backend, and Database\schema.sql...
for %%D in (%SYNC_FOLDERS%) do (
  if exist "%SRC_ROOT%\%%D" (
    echo   Syncing folder: %%D
    robocopy "%SRC_ROOT%\%%D" "%APP_DIR%\%%D" /MIR /XD node_modules .next __pycache__ /XF .env .env.local /NFL /NDL /NJH /NJS /NC /NS /NP
    if errorlevel 8 (
      echo [ERROR] Failed syncing folder: %%D
      goto :cleanup_fail
    )
  ) else (
    echo   [WARN] Folder not found in ZIP, skipped: %%D
  )
)

for %%F in (%SYNC_FILES%) do (
  if exist "%SRC_ROOT%\%%F" (
    for %%A in ("%APP_DIR%\%%F") do (
      if not exist "%%~dpA" mkdir "%%~dpA" >nul 2>nul
    )
    copy /Y "%SRC_ROOT%\%%F" "%APP_DIR%\%%F" >nul
    if errorlevel 1 (
      echo [ERROR] Failed copying file: %%F
      goto :cleanup_fail
    )
    echo   Updated file: %%F
  ) else (
    echo   [WARN] File not found in ZIP, skipped: %%F
  )
)

echo [4/4] Removing temporary ZIP and extracted files...
rmdir /s /q "%WORK_DIR%" >nul 2>nul

echo.
echo [SUCCESS] Update complete. Database\data and local configs were preserved.
echo.
choice /C YN /M "Rebuild and restart database, backend, and frontend containers now"
if errorlevel 2 goto :done
if errorlevel 1 (
  cd /d "%APP_DIR%"
  docker compose up -d --build --renew-anon-volumes database backend frontend
  if errorlevel 1 (
    echo [WARN] Docker rebuild failed. Make sure Docker Desktop is running, or run start-lan-windows.bat.
  )
)

:done
pause
exit /b 0

:cleanup_fail
if exist "%WORK_DIR%" rmdir /s /q "%WORK_DIR%" >nul 2>nul
echo.
echo [FAILED] Update aborted. Temporary ZIP files were removed.
pause
exit /b 1
