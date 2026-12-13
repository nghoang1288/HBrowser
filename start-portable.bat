@echo off
setlocal
set "APP_ROOT=%~dp0"
set "SHARDBROWSER_PORTABLE_DIR=%APP_ROOT%portable-data"
set "SHARDBROWSER_PUBLISHER_ENGINE=%APP_ROOT%publisher-engine\cli.py"
set "TOOLCHAIN_BIN=%APP_ROOT%build\toolchain\llvm-mingw-20261117-ucrt-x86_64\bin"
set "PATH=%TOOLCHAIN_BIN%;%USERPROFILE%\.cargo\bin;%PATH%"
set "LIBRARY_PATH=%USERPROFILE%\.rustup\toolchains\1.100.0-x86_64-pc-windows-gnu\lib\rustlib\x86_64-pc-windows-gnu\lib\self-contained"

if exist "%APP_ROOT%HBrowser.exe" (
    start "" "%APP_ROOT%HBrowser.exe"
    exit /b 0
)
if exist "%APP_ROOT%src-tauri\target\x86_64-pc-windows-gnu\release\shardbrowser-launcher.exe" (
    start "" "%APP_ROOT%src-tauri\target\x86_64-pc-windows-gnu\release\shardbrowser-launcher.exe"
    exit /b 0
)

cd /d "%APP_ROOT%"
npm run tauri dev
