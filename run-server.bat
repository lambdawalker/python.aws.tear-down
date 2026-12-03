@echo off
setlocal EnableExtensions DisableDelayedExpansion
uv.exe run --locked --project "%~dp0." aws-inventory --web %*
exit /b %errorlevel%
