@echo off
setlocal EnableDelayedExpansion
chcp 65001 >nul
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
set "PYTHON=%ROOT%\venv\Scripts\python.exe"

cd /d "%ROOT%"

:menu
cls
echo ============================================================================
echo   Vilnius for BeamNG.Earth - All-in-One Project Manager
echo ============================================================================
echo   Workspace: %ROOT%
echo.
echo   [1] Start BeamNG.Earth Server (Vilnius Live 2-Tier Streamer, Lean RAM)
echo   [2] Download / Update Vilnius 3D Buildings (Pastatai_3D - No API Key)
echo   [3] Selective LiDAR 1m DTM Downloader (Geoportal.lt - No API Key)
echo   [4] Offline LoD2 + Photomesh Batch Builder (Headless Blender Cycles)
echo   [5] First-Time Python Setup (Create venv + Install Dependencies)
echo   [6] Check Status ^& Prerequisites
echo   [7] Data ^& API Setup Instructions
echo   [Q] Quit
echo.
set "CHOICE="
set /p "CHOICE=Select an option: "
if /i "%CHOICE%"=="1" goto start_server
if /i "%CHOICE%"=="2" goto ingest_pastatai
if /i "%CHOICE%"=="3" goto lidar_dl
if /i "%CHOICE%"=="4" goto offline_builder
if /i "%CHOICE%"=="5" goto py_setup
if /i "%CHOICE%"=="6" goto check_status
if /i "%CHOICE%"=="7" goto data_guide
if /i "%CHOICE%"=="Q" goto :eof
goto menu

:start_server
call "%ROOT%\run_vilnius.bat"
goto menu

:ingest_pastatai
echo.
echo Ingesting existing Vilnius LoD2/LoD3 buildings from opencity.idvilnius.lt...
"%PYTHON%" "%ROOT%\scripts\ingest_vilnius_pastatai.py"
echo.
pause
goto menu

:lidar_dl
call "%ROOT%\download_lidar.bat"
goto menu

:offline_builder
call "%ROOT%\vilnius_builder.bat"
goto menu

:py_setup
echo.
if not exist "%PYTHON%" (
  echo Creating Python virtual environment in %ROOT%\venv ...
  python -m venv "%ROOT%\venv"
)
echo Installing Vilnius Python requirements...
"%PYTHON%" -m pip install --upgrade pip
"%PYTHON%" -m pip install -r "%ROOT%\requirements-vilnius.txt"
echo.
echo Setup complete!
pause
goto menu

:check_status
echo.
echo === Prerequisites ^& Data Status ===
if exist "%PYTHON%" (echo   [OK]      Python venv        : %PYTHON%) else (echo   [MISSING] Python venv        : Run option [5])
if exist "%ROOT%\tools\texconv.exe" (echo   [OK]      DirectXTex texconv : %ROOT%\tools\texconv.exe) else (echo   [MISSING] DirectXTex texconv : Download from github.com/microsoft/DirectXTex/releases into tools\)
if exist "%ROOT%\data\lithuania\pastatai_3d\metadata.json" (echo   [OK]      Pastatai_3D cache  : data\lithuania\pastatai_3d) else (echo   [MISSING] Pastatai_3D cache  : Run option [2])
if exist "%ROOT%\data\lithuania\i3s_vilnius\manifest.json" (echo   [OK]      Vilnius_mesh_2022  : data\lithuania\i3s_vilnius\manifest.json) else (echo   [MISSING] Vilnius_mesh_2022  : Run tools_vilnius_i3s.py to build manifest.json)
if exist "%ROOT%\data\lithuania\raw\LiDAR_lapai_URL.csv" (echo   [OK]      LiDAR manifest CSV : data\lithuania\raw\LiDAR_lapai_URL.csv) else (echo   [MISSING] LiDAR manifest CSV : Download Lidar_DR_LT sheet index from geoportal.lt)
if exist "%ROOT%\data\lithuania\terrarium\.done_sheets.txt" (
  for /f %%C in ('find /c /v "" ^< "%ROOT%\data\lithuania\terrarium\.done_sheets.txt"') do echo   [OK]      LiDAR DTM sheets   : %%C merged in data\lithuania\terrarium
) else (
  echo   [MISSING] LiDAR DTM sheets   : Run option [3]
)
echo.
pause
goto menu

:data_guide
echo.
echo === Data ^& API Sources (NO API KEYS REQUIRED) ===
echo.
echo 1. Vilnius 3D Buildings (Pastatai_3D - Existing Only):
echo    Public ArcGIS I3S SceneServer:
echo    https://opencity.idvilnius.lt/server/rest/services/Hosted/Pastatai_3D/SceneServer/layers/0
echo    -^> Run option [2] in this menu.
echo.
echo 2. Vilnius 2022 Photomesh (Vilnius_mesh_2022):
echo    Public ArcGIS I3S SceneServer:
echo    https://opencity.idvilnius.lt/server/rest/services/3D/Vilnius_mesh_2022/SceneServer/layers/0
echo    -^> Fetched automatically on-demand as you drive!
echo.
echo 3. Lithuania 1m LiDAR DTM (Geoportal.lt Lidar_DR_LT):
echo    https://www.geoportal.lt/ (Download Lidar_DR_LT M1:10000 URL CSV for Vilnius)
echo    Save as: data\lithuania\raw\LiDAR_lapai_URL.csv
echo    -^> Then run option [3] to selectively download sheets.
echo.
echo 4. Microsoft DirectXTex (texconv.exe - BC1_UNORM_SRGB DDS encoder):
echo    https://github.com/microsoft/DirectXTex/releases
echo    Place texconv.exe in: tools\texconv.exe
echo.
echo 5. Optional: Blender 3.2.2 (only needed for option [4] offline Cycles baking).
echo.
pause
goto menu
