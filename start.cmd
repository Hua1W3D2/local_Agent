@echo off
setlocal
cd /d "%~dp0"
if exist "%~dp0.venv\Scripts\python.exe" goto :venv
where.exe py.exe >nul 2>nul
if not errorlevel 1 goto :python_launcher
where.exe python.exe >nul 2>nul
if not errorlevel 1 goto :python_path
echo Python 3.11+ is required. Install Python and reopen this window.
set "agent_exit_code=1"
goto :finish

:venv
"%~dp0.venv\Scripts\python.exe" "%~dp0launch.py" %*
set "agent_exit_code=%errorlevel%"
goto :finish

:python_launcher
py.exe -3 "%~dp0launch.py" %*
set "agent_exit_code=%errorlevel%"
goto :finish

:python_path
python.exe "%~dp0launch.py" %*
set "agent_exit_code=%errorlevel%"

:finish
if not "%agent_exit_code%"=="0" if not "%agent_exit_code%"=="130" (
    echo.
    echo Agent startup failed. See the message above.
    pause
)
exit /b %agent_exit_code%
