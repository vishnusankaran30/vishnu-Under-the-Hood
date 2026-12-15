@echo off
REM Double-click to start the portfolio on Windows (first run sets everything up).
cd /d "%~dp0"
if not exist .venv (
  echo Creating virtual environment...
  py -m venv .venv || python -m venv .venv
)
call .venv\Scripts\activate.bat
pip install -q -r requirements.txt
if not exist .env (
  copy .env.example .env >nul
  echo Created .env - open it in VS Code and fill SECRET_KEY etc.
)
python app.py
pause
