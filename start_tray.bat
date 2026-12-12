@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
    echo First run: setting up Python environment...
    python -m venv .venv || exit /b 1
    ".venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check -r requirements.txt || exit /b 1
)
if not exist ".venv\Scripts\GazeSwitch.exe" ".venv\Scripts\python.exe" make_exe.py
start "" ".venv\Scripts\GazeSwitch.exe" gaze_tray.pyw
