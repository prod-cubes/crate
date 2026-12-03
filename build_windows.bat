@echo off
setlocal
cd /d "%~dp0"
title Building crate

echo.
echo ===  crate: build the Windows program  ===
echo.

rem  Normal build = one single .exe. Run "build_windows.bat folder" for a folder instead (starts faster, and
rem  antivirus programs are less suspicious of it).
set MODE=--onefile
if /i "%~1"=="folder" set MODE=--onedir

where py >nul 2>nul
if errorlevel 1 (
    echo Python was not found. Install it from https://www.python.org/downloads/
    echo and tick "Add python.exe to PATH" on the first screen, then run this again.
    goto :fail_quiet
)

echo Step 1 of 3: installing the build tools...
py -m pip install --upgrade pip pyinstaller mutagen send2trash numpy faster-whisper av sounddevice
if errorlevel 1 goto :fail

if not exist app.ico (
    echo Drawing the icon...
    py make_icon.py
    if errorlevel 1 goto :fail
)

echo.
echo Step 2 of 3: building. This takes a minute or two...
py -m PyInstaller --noconfirm --clean %MODE% --windowed ^
    --name "crate" --icon app.ico ^
    --add-data "explicit_words.txt;." --add-data "genres.txt;." --add-data "app.ico;." --add-data "app.png;." --add-data "logo.png;." --add-data "fonts;fonts" --collect-all faster_whisper --collect-all ctranslate2 --collect-all tokenizers --collect-all onnxruntime --collect-all av --hidden-import sounddevice --collect-all _sounddevice_data ^
    crate_gui.py
if errorlevel 1 goto :fail

echo.
echo Step 3 of 3: tidying up...
if exist tools (
    if "%MODE%"=="--onefile" (
        xcopy /e /i /y tools "dist\tools" >nul
    ) else (
        xcopy /e /i /y tools "dist\crate\tools" >nul
    )
)

echo.
echo ===  Done!  ===
if "%MODE%"=="--onefile" (
    echo Your program: dist\crate.exe
) else (
    echo Your program: dist\crate\crate.exe
)
echo.
pause
exit /b 0

:fail
echo.
echo The build failed. Scroll up to find the first error message and send it to me.
:fail_quiet
echo.
pause
exit /b 1
