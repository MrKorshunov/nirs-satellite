@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
echo.
echo ====================================================
echo ESA Swarm - extended orbit validation
echo ====================================================
echo.
if not exist ".venv\Scripts\python.exe" (
    echo Python environment not found. Run SETUP_NIRS.cmd first.
    pause
    exit /b 1
)
echo Preparing hash-pinned NASA OMNI and NAIF inputs...
".venv\Scripts\python.exe" -m experiments.esa_orbit_validation.fetch_auxiliary_data
if errorlevel 1 (
    echo Could not fetch or verify the required auxiliary inputs.
    echo Check the official-source links in experiments\esa_orbit_validation\data\README.md
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m experiments.esa_orbit_validation.full_run
set "RUN_EXIT=%ERRORLEVEL%"
echo.
if not "%RUN_EXIT%"=="0" (
    echo The experiment needs the reviewed official ESA files in:
    echo experiments\esa_orbit_validation\data\raw
    echo Follow experiments\esa_orbit_validation\data\README.md
    echo.
)
pause
exit /b %RUN_EXIT%
