@echo off
cd /d "%~dp0"
echo Deal alerts are running. Leave this window open; close it to stop.
python vinted_scout.py watch --every 10
pause
