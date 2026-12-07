@echo off
setlocal
cd /d %~dp0
py -3.11 -m venv .venv
call .venv\Scripts\activate
python -m pip install --upgrade pip
pip install -r requirements.txt pyinstaller
pyinstaller --noconfirm --clean --onefile --name KISAutoTrader --collect-all uvicorn --add-data "ui;ui" app.py
echo.
echo Build complete: dist\KISAutoTrader.exe
pause
