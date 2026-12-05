@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
if not exist ".venv\Scripts\python.exe" (
    echo Python environment not found. Run SETUP_NIRS.cmd first.
    pause
    exit /b 1
)
if not defined NIRS_VIZ_DIR set "NIRS_VIZ_DIR=%TEMP%\NIRS_Satellite\viz"
echo Preparing hash-checked IERS, OMNI and NAIF inputs...
".venv\Scripts\python.exe" -m experiments.esa_orbit_validation.fetch_auxiliary_data
if errorlevel 1 (
    echo Could not prepare the required official auxiliary inputs.
    pause
    exit /b 1
)
set "RUN_TAG=%RANDOM%%RANDOM%"
set "OUTPUT=mission05_hf_orbit_%RUN_TAG%"
echo Running one rounded-up orbit and writing a Vizard playback file...
".venv\Scripts\python.exe" -m experiments.mission_03.run ^
    --config inputs\physical\mission_mixed_demo.json ^
    --force-model research_high_fidelity ^
    --space-weather-mode constant ^
    --orbits 1 ^
    --viz-mode file ^
    --output-name "%OUTPUT%" ^
    --require-all-complete
if errorlevel 1 goto fail
echo.
echo One-orbit run completed.
echo Simulation results: results\%OUTPUT%
echo Vizard playback: %NIRS_VIZ_DIR%\%OUTPUT%.bin
echo In Vizard, use Select to choose the playback file, then Start Visualization.
pause
exit /b 0
:fail
echo.
echo One-orbit run failed. Inspect the error above and results\%OUTPUT%.
pause
exit /b 1
