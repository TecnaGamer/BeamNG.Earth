@echo off
setlocal EnableDelayedExpansion
set "ROOT=K:\SteamLibrary\steamapps\common\BeamNG.drive.earth"
set "PY=%ROOT%\venv\Scripts\python.exe"
set "CLI=%ROOT%\scripts\vilnius_batch_pipeline.py"

:menu
cls
echo ============================================================
echo   Vilnius LoD2 + Photomesh Builder (16GB RAM Safe)
echo ============================================================
echo.
echo   [1] Preview build plan (Dry Run)
echo   [2] Build Old Town + Snipiskes (recommended first run)
echo   [3] Build Entire City (resumable - Ctrl+C anytime)
echo   [4] Retry failed chunks only
echo   [5] Choose active zones for BeamNG (FPS / RAM control)
echo   [6] Re-bake a single chunk
echo   [7] Start Vilnius Server (run_vilnius.bat)
echo   [0] Exit
echo.
set /p CHOICE="Pick an option (0-7): "

if "%CHOICE%"=="1" goto dryrun
if "%CHOICE%"=="2" goto starter
if "%CHOICE%"=="3" goto allcity
if "%CHOICE%"=="4" goto retry
if "%CHOICE%"=="5" goto activate
if "%CHOICE%"=="6" goto single
if "%CHOICE%"=="7" goto server
if "%CHOICE%"=="0" exit /b 0
goto menu

:dryrun
echo.
"%PY%" "%CLI%" --dry-run
echo.
pause
goto menu

:starter
echo.
echo Building Old Town (250m BC7) + Snipiskes (500m BC1)...
echo Press Ctrl+C anytime to pause; re-run to resume.
echo.
"%PY%" "%CLI%" --zones old_town,snipiskes
echo.
pause
goto menu

:allcity
echo.
echo Building all discovered Vilnius zones (sequential, 16GB safe)...
echo Press Ctrl+C anytime to pause; re-run to resume.
echo.
"%PY%" "%CLI%" --zones all --workers 1
echo.
pause
goto menu

:retry
echo.
"%PY%" "%CLI%" --retry-failed
echo.
pause
goto menu

:activate
echo.
echo Available zones: old_town, snipiskes, naujamiestis, uzupis_rasos,
echo   zverynas_zirmunai, aplinkkelis_west, aplinkkelis_north,
echo   aplinkkelis_east, aplinkkelis_south, all
echo.
set /p ZONES="Enter zones to load in BeamNG (default: old_town,snipiskes): "
if "%ZONES%"=="" set "ZONES=old_town,snipiskes"
"%PY%" "%CLI%" --activate-zones "%ZONES%"
echo.
pause
goto menu

:single
echo.
set /p CHUNK="Enter chunk coordinates (e.g. 2_-1): "
set /p CSIZE="Enter chunk size (250 for Old Town, 500 for outer city, default 250): "
if "%CSIZE%"=="" set "CSIZE=250"
if not "%CHUNK%"=="" "%PY%" "%CLI%" --chunk "%CHUNK%" --chunk-size %CSIZE% --force
echo.
pause
goto menu

:server
call "%ROOT%\run_vilnius.bat"
goto menu
