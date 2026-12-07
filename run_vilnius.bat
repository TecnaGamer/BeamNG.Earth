@echo off
setlocal
set "ROOT=K:\SteamLibrary\steamapps\common\BeamNG.drive.earth"
set "BNE_LOCAL_DEM_DIR=%ROOT%\data\lithuania\terrarium"
set "BNE_LOD2_DIR=%ROOT%\data\lithuania\lod2"
rem Real-time 2-tier Vilnius streamer: Pastatai_3D LoD2/LoD3 + pure-Python photomesh facade projection (<500 MB RAM, zero Blender)
set "BNE_VILNIUS_STREAM=1"
set "BNE_PASTATAI_DIR=%ROOT%\data\lithuania\pastatai_3d"
set "BNE_FACADE_I3S_DIR=%ROOT%\data\lithuania\i3s_vilnius"
set "BNE_TEXCONV_EXE=%ROOT%\tools\texconv.exe"
rem Offline static chunk mode (set to 1 and run vilnius_builder.bat option [5] to switch back to static Blender bakes)
set "BNE_VILNIUS_LOD2_STATIC=0"
set "BNE_GEN_GROUND=off"
set "BNE_ROADSIGNS=on"
set "BNE_DIRSIGNS=on"
set "BNE_REGIONAL_POLES=europe"
set "BNE_RAIL_XING=1"
set "BNE_CATENARY=1"
set "BNGE_CACHE_DIR=%ROOT%\cache"
set "BNE_REVISIT_MB=20000"
set "BNGE_BUDGET=lean"
set "BNGEARTH_RESTARTABLE=1"
set "PYTHON=%ROOT%\venv\Scripts\python.exe"
set "EARTHD=%ROOT%\BeamNG.Earth\server\earthd.py"
set "USER_DIR=K:\SteamLibrary\steamapps\common\beamNG.drive.mods\current"

cd /d "%ROOT%\BeamNG.Earth"

echo Starting BeamNG.Earth server (Vilnius 1m DEM + ORT10LT + LOD2 enabled)...
echo   Local DEM : %BNE_LOCAL_DEM_DIR%
echo   Local LOD2: %BNE_LOD2_DIR%
echo   Cache dir : %BNGE_CACHE_DIR%
echo   User dir  : %USER_DIR%
echo.

:loop
"%PYTHON%" "%EARTHD%" ^
  --user-dir "%USER_DIR%" ^
  --cache-dir "%BNGE_CACHE_DIR%" ^
  --cache-cap 50 ^
  --deshadow off ^
  --near-visual detail ^
  --airports on ^
  --sea on ^
  --trees on ^
  --buildings on ^
  --gas-stations on %*

if errorlevel 85 if not errorlevel 86 (
  echo.
  echo Restarting world server as requested...
  echo.
  goto loop
)

echo.
echo The server has stopped.
pause
