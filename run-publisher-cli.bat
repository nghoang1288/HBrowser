@echo off
setlocal
set "APP_ROOT=%~dp0"
set "SHARDBROWSER_PORTABLE_DIR=%APP_ROOT%portable-data"
python -u "%APP_ROOT%publisher-engine\cli.py" %*
