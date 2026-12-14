@echo off
cd /d "%~dp0"
set "PY=C:\Users\10MICRO-34\.workbuddy\binaries\python\versions\3.13.12\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" bench_menu.py
