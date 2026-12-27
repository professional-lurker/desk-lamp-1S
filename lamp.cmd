@echo off
if "%~1"=="" (start "" "%~dp0venv\Scripts\pythonw.exe" "%~dp0lamp.py") else ("%~dp0venv\Scripts\python.exe" "%~dp0lamp.py" %*)
