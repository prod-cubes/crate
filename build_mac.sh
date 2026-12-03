#!/bin/bash
# Builds "crate.app" and a .dmg disk image. Run this on a Mac:  bash build_mac.sh
set -e
cd "$(dirname "$0")"

echo
echo "===  crate: build the Mac app  ==="
echo
command -v python3 >/dev/null || { echo "Python 3 was not found. Install it from https://www.python.org/downloads/"; exit 1; }

echo "Step 1 of 4: installing the build tools..."
python3 -m pip install --upgrade pip pyinstaller mutagen send2trash numpy faster-whisper av sounddevice

echo "Step 2 of 4: checking the icon..."
[ -f app.icns ] || { echo "app.icns is missing. It ships with the repository: download it again."; exit 1; }

echo "Step 3 of 4: building the app. This takes a minute or two..."
python3 -m PyInstaller --noconfirm --clean --windowed \
    --name "crate" --icon app.icns \
    --add-data "explicit_words.txt:." --add-data "genres.txt:." --add-data "app.png:." --add-data "logo.png:." --add-data "fonts:fonts" --collect-all faster_whisper --collect-all ctranslate2 --collect-all tokenizers --collect-all onnxruntime --collect-all av --hidden-import sounddevice --collect-all _sounddevice_data \
    crate_gui.py

echo "Step 4 of 4: making the .dmg..."
rm -f "dist/crate-mac.dmg"
hdiutil create -volname "crate" -srcfolder "dist/crate.app" \
    -ov -format UDZO "dist/crate-mac.dmg"

echo
echo "===  Done!  ==="
echo "Your app:        dist/crate.app"
echo "Your disk image: dist/crate-mac.dmg"
