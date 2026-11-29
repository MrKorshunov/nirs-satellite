@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
if not exist ".venv\Scripts\python.exe" (
    echo Python environment not found. Run SETUP_NIRS.cmd first.
    pause
    exit /b 1
)
echo Preparing hash-checked IERS, OMNI and NAIF inputs...
".venv\Scripts\python.exe" -m experiments.esa_orbit_validation.fetch_auxiliary_data
if errorlevel 1 (
    echo Could not prepare the required official auxiliary inputs.
    pause
    exit /b 1
)
set "RUN_TAG=%RANDOM%%RANDOM%"
set "OUTPUT=mission05_hf6h_%RUN_TAG%"
echo Running Mission 05 for six hours with the integrated force model...
".venv\Scripts\python.exe" -m experiments.mission_03.run ^
    --config inputs\physical\mission_mixed_demo.json ^
    --force-model research_high_fidelity ^
    --space-weather-mode constant ^
    --duration-hours 6 ^
    --viz-mode off ^
    --output-name "%OUTPUT%" ^
    --require-all-complete
if errorlevel 1 goto fail
echo.
echo Mission 05 six-hour run completed.
echo Results: results\%OUTPUT%
pause
exit /b 0
:fail
echo.
echo Mission 05 high-fidelity run failed. Inspect the error above and results\%OUTPUT%.
pause
exit /b 1
