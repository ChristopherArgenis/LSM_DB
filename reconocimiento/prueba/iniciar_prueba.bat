@echo off
cd /d "%~dp0"
echo Abriendo la prueba de deletreo en http://localhost:8765 ...
start "" http://localhost:8765/index.html
python -m http.server 8765
if errorlevel 1 py -m http.server 8765
pause
