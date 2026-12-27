@echo off
rem Makes the Python environment that lamp.cmd and build.cmd use. Needs 64-bit Python 3.12.
rem Every package must match its checksum, and none may bring in another that isn't listed.
cd /d "%~dp0"
if not defined PYTHON set "PYTHON=py -3.12"
%PYTHON% -m venv venv || exit /b 1
venv\Scripts\python.exe -m pip install --no-deps --require-hashes --only-binary :all: -r requirements.txt || exit /b 1
venv\Scripts\python.exe -m pip install --no-deps --require-hashes --no-build-isolation -r requirements-source.txt || exit /b 1
