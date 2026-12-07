@echo off
setlocal
set "SCRIPT_DIR=%~dp0"
set "PYTHONPATH=%SCRIPT_DIR%;%PYTHONPATH%"
set "SHARED_PYW=%SCRIPT_DIR%..\..\googletts_package_shorts_venv\Scripts\pythonw.exe"

if exist "%SHARED_PYW%" (
    start "" "%SHARED_PYW%" -m quick_num_snap --tray %*
    exit /b 0
)

where pyw >nul 2>nul
if %ERRORLEVEL%==0 (
    start "" pyw -3 -m quick_num_snap --tray %*
    exit /b 0
)

where pythonw >nul 2>nul
if %ERRORLEVEL%==0 (
    start "" pythonw -m quick_num_snap --tray %*
    exit /b 0
)

python -m quick_num_snap --tray %*
