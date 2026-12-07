@echo off
cd /d %~dp0
if not exist .venv (
  echo Creating Python environment...
  python -m venv .venv
)
call .venv\Scripts\activate
pip install -q -r requirements.txt
python run_matrix_databento.py %*
pause
