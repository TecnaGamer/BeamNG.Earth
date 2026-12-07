@echo off
setlocal EnableDelayedExpansion
chcp 65001 >nul
set "ROOT=K:\SteamLibrary\steamapps\common\BeamNG.drive.earth"
set "PYTHON=%ROOT%\venv\Scripts\python.exe"
set "HELPER=%ROOT%\scripts\select_lidar.py"
set "SCRIPT=%ROOT%\tools_lt_lidar.py"

cd /d "%ROOT%"

:menu
cls
echo ============================================================================
echo   Vilnius Geoportal.lt LiDAR Selective Downloader (1m DTM - Terrarium WebP)
echo ============================================================================
echo.

"%PYTHON%" "%HELPER%" --list

echo.
echo Options:
echo   - Enter numbers separated by spaces (e.g. 1 3 5) or ranges (e.g. 1-4)
echo   - Or enter sheet IDs directly (e.g. 77/32 75/31)
echo   - Or type ALL to download all remaining sheets
echo   - Or type Q to quit
echo.
set "PICK="
set /p "PICK=Your choice: "
if /i "%PICK%"=="" goto menu
if /i "%PICK%"=="Q" goto :eof

if /i "%PICK%"=="ALL" (
  echo.
  echo Downloading and converting ALL remaining LiDAR sheets...
  "%PYTHON%" "%SCRIPT%" --all
  echo.
  pause
  goto menu
)

set "SHEETS="
for /f "usebackq delims=" %%S in (`venv\Scripts\python.exe scripts\select_lidar.py --resolve %PICK%`) do set "SHEETS=%%S"

if "%SHEETS%"=="" (
  echo.
  echo Invalid selection. Press any key to try again...
  pause >nul
  goto menu
)

echo.
echo Selected sheets: %SHEETS%
echo.
"%PYTHON%" "%SCRIPT%" --sheets %SHEETS%
echo.
pause
goto menu
