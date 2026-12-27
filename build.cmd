@echo off
rem Rebuilds DeskLamp.exe from lamp.py, ui.html and scene.json (made by model\render.cmd). Close the app first.
cd /d "%~dp0"
venv\Scripts\python.exe -m PyInstaller --noconfirm --clean --onefile --windowed --exclude-module orjson --name DeskLamp --icon "%~dp0icon.ico" --version-file "%~dp0version.txt" --add-data "%~dp0ui.html;." --add-data "%~dp0scene.json;." --distpath . --workpath "%TEMP%\desk-lamp-build" --specpath "%TEMP%\desk-lamp-build" lamp.py
