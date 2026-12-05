@echo off
title PestAlert - Vibration Analysis Instrument
cd /d "%~dp0"
echo Starting PestAlert Flask Server...
echo Open http://127.0.0.1:5000 in your browser.
start "" "http://127.0.0.1:5000"
python app.py
pause
