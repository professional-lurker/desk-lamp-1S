@echo off
rem Rebuilds the lamp model, its renders and scene.json. Takes a few minutes; run build.cmd afterwards.
rem Needs Blender 5.2 and a Python with numpy and Pillow. Set BLENDER or PYTHON if yours are somewhere else.
cd /d "%~dp0"
if not defined BLENDER set "BLENDER=C:\Program Files\Blender Foundation\Blender 5.2\blender.exe"
if not defined PYTHON set "PYTHON=python"
"%BLENDER%" -b --python-exit-code 1 -P lamp_model.py -- "%TEMP%\desk-lamp-renders" final || exit /b 1
"%PYTHON%" pack.py "%TEMP%\desk-lamp-renders"
