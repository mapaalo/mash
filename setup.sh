#!/bin/bash
# Builds Mash.app on an Apple Silicon or Intel Mac. Needs Homebrew (https://brew.sh).
set -e
cd "$(dirname "$0")"
command -v brew >/dev/null || { echo "Install Homebrew first: https://brew.sh"; exit 1; }
for pkg in rust node ffmpeg rubberband uv; do
  brew list "$pkg" >/dev/null 2>&1 || brew install "$pkg"
done
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r engine/requirements.txt
npm install
npx tauri build
echo
echo "Built: src-tauri/target/release/bundle/macos/Mash.app"
echo "Drag it to Applications. Keep this folder where it is: the app runs its audio engine from here."
