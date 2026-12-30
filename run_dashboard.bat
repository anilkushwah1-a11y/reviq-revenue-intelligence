@echo off
REM Starts the RevIQ dashboard at http://localhost:8610 (port set in .streamlit\config.toml).
REM Keep this window open while you use the dashboard; close it to stop the server.
cd /d "%~dp0"
start "" http://localhost:8610
python -m streamlit run app\app.py
