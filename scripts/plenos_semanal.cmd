@echo off
rem Lo lanza el Programador de tareas (ver scripts\programar_plenos.ps1).
cd /d "%~dp0.."
set PYTHONIOENCODING=utf-8
if not exist data\cache mkdir data\cache
echo ==== %DATE% %TIME% >> data\cache\plenos_semanal.log
py -m scripts.traer_plenos --publicar >> data\cache\plenos_semanal.log 2>&1
set CODIGO=%ERRORLEVEL%
echo fin: %CODIGO% >> data\cache\plenos_semanal.log
exit /b %CODIGO%
