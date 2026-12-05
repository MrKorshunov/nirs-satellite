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
echo Comparing Mission 05 force propagation at 10, 5, 2.5, 1.25 and 1 s...
".venv\Scripts\python.exe" -m experiments.mission_03.orbit_convergence
set "RUN_EXIT=%ERRORLEVEL%"
echo.
if not "%RUN_EXIT%"=="0" (
    echo Convergence gate failed. Inspect the saved step summaries and logs.
    pause
    exit /b %RUN_EXIT%
)
echo Mission 05 force-model convergence gate passed.
echo Open results\mission05_orbit_convergence_*
pause
exit /b 0
