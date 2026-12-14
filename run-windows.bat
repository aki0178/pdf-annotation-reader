@echo off
chcp 65001 >nul
cd /d %~dp0
py -3.12 --version >nul 2>nul
if errorlevel 1 (
  echo Python 3.12 が見つかりません。Python 3.12をインストールしてください。
  pause
  exit /b 1
)
if not exist .venv (
  py -3.12 -m venv .venv
)
call .venv\Scripts\activate.bat
python -c "import PySide6, fitz, pikepdf, fontTools" >nul 2>nul
if errorlevel 1 (
  python -m pip install --upgrade pip
  python -m pip install -r requirements.txt
)
if not exist samples\sample-drawing.pdf python scripts\make_sample.py
set PYTHONPATH=src
python -m pdf_annotation_reader samples\sample-drawing.pdf
pause
