@echo off
cd /d "%~dp0"
python vinted_scout.py %*
if errorlevel 9009 (
  echo Python is not installed. Get it from https://www.python.org/downloads/ and tick "Add Python to PATH".
  pause
)
