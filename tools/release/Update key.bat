@echo off
title PiPrompter update key
powershell.exe -NoProfile -STA -ExecutionPolicy Bypass -File "%~dp0key.ps1"
echo.
pause
