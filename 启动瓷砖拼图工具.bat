@echo off
setlocal
cd /d "%~dp0"
python tile_stitcher_gui.py
if errorlevel 1 pause
