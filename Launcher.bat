@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

title Olimex FabGL Media Streamer - Launcher

:: 1. Detect Python interpreter (python or py -3)
set "PY_CMD="
where python >nul 2>&1 && (
    python -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>&1 && set "PY_CMD=python"
)
if not defined PY_CMD (
    where py >nul 2>&1 && (
        py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>&1 && set "PY_CMD=py -3"
    )
)
if not defined PY_CMD (
    echo [ERROR] Python 3.10+ not found. Please install Python from https://www.python.org/
    pause
    exit /b 1
)

:: 2. Fast dependency check (zero overhead if everything is already installed)
%PY_CMD% -c "import PySide6, numpy, moderngl, mss, serial, PIL, esptool, soundcard" >nul 2>&1
if errorlevel 1 (
    echo [SETUP] Installing missing Python dependencies...
    %PY_CMD% -m pip install --upgrade pip >nul 2>&1
    %PY_CMD% -m pip install -r "%~dp0requirements.txt"
    if errorlevel 1 (
        echo [RETRY] Installing with --user flag...
        %PY_CMD% -m pip install --user -r "%~dp0requirements.txt"
    )
    %PY_CMD% -c "import PySide6, numpy, moderngl, mss, serial, PIL, esptool, soundcard" >nul 2>&1
    if errorlevel 1 (
        echo [ERROR] Failed to verify required Python packages. See messages above.
        pause
        exit /b 1
    )
)

:: 3. Locate pythonw.exe alongside the verified Python interpreter so terminal closes cleanly
for /f "delims=" %%P in ('%PY_CMD% -c "import sys, os; pw=os.path.join(os.path.dirname(sys.executable), 'pythonw.exe'); print(pw if os.path.exists(pw) else sys.executable)"') do set "PYW_EXE=%%P"

:: 4. Launch GUI detached and close this console window immediately
start "" "%PYW_EXE%" "%~dp0olimex_streamer.py"
exit /b 0
