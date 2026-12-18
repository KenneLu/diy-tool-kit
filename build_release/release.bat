@echo off
rem build_release: tag the current commit and push the tag; a v* tag triggers
rem .github/workflows/release.yml which builds and publishes the release.
rem ASCII only in this file: cmd.exe parses it with the OEM code page.

rem Version from the same single source as build.bat (src\app_params.py).
rem Two-step parse avoids swallowing trailing comments into VERSION.
set VERSION=
for /f "tokens=2 delims==" %%a in ('%SystemRoot%\System32\findstr.exe /b /c:"VERSION = " src\app_params.py') do set VERSION=%%a
if defined VERSION for /f "tokens=1" %%a in ("%VERSION:"=%") do set VERSION=%%a
if not defined VERSION (
  echo [ERROR] Cannot read VERSION from src\app_params.py.
  exit /b 1
)
set TAG=v%VERSION%
echo [VERSION] %VERSION%   [TAG] %TAG%

git rev-parse -q --verify "refs/tags/%TAG%" >nul 2>&1
if not errorlevel 1 (
  echo [ERROR] tag %TAG% already exists.
  exit /b 1
)

set /p CONFIRM=Tag %TAG% and push? (y/N)
if /i not "%CONFIRM%"=="y" (
  echo cancelled.
  exit /b 1
)

git tag "%TAG%" || exit /b 1
git push origin "%TAG%" || exit /b 1
echo [DONE] tag pushed; watch the Actions tab for the release build.
