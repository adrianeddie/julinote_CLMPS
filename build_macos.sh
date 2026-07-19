#!/usr/bin/env bash
# Julinote - build_macos.sh
# Builds all four Julinote apps with PyInstaller for macOS (.app bundles
# for the three GUI apps, a plain executable for server), and lays out a
# simple portable install under dist/ plus an install script. No .dmg
# packaging - a plain portable build was the chosen scope (see build.ps1
# for the Windows equivalent, which does produce a full installer via
# Inno Setup - macOS intentionally stays simpler).
#
#   bash installer/build_macos.sh
#
# Must be run ON a Mac - PyInstaller cannot cross-compile from Windows/
# Linux. This script was written without access to a Mac to test it on;
# treat it as best-effort until it's actually been run once.
#
# Requires: python3 + pip. Tkinter ships with python.org's macOS
# installers; on Homebrew Python you may additionally need:
#   brew install python-tk
#
# Deliberately avoids bash-4+-only syntax (associative arrays, ${var^}
# case conversion) since /bin/bash on macOS is still the old 3.2 that
# shipped years ago (Apple stopped updating it for licensing reasons) -
# `env bash` on a stock Mac resolves there unless the user has put a
# newer Homebrew bash first on PATH, so this can't assume bash 4+.

set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
ROOT="$(pwd)"

echo "==> Installing Python dependencies..."
python3 -m pip install -r requirements.txt

echo "==> Cleaning previous build/dist output..."
rm -rf build dist

for name in server teacher receiver student; do
    echo "==> Building $name ..."
    python3 -m PyInstaller --name "$name" --noconfirm --clean \
        --windowed \
        --icon "$ROOT/assets/icons/julinote.icns" \
        --add-data "$ROOT/assets:assets" \
        "$name.py"
done

cat > dist/install.sh <<'EOF'
#!/usr/bin/env bash
# Copies the .app bundles build_macos.sh just built into /Applications.
# Run this from the dist/ folder.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

install_app() {
    id="$1"; display_name="$2"
    if [ -d "$id/$id.app" ]; then
        rm -rf "/Applications/$display_name.app"
        cp -r "$id/$id.app" "/Applications/$display_name.app"
        echo "Installed $display_name.app to /Applications"
    fi
}

install_app teacher  "Julinote Teacher"
install_app receiver "Julinote ICT Receiver"
install_app student  "Julinote Student"

echo ""
echo "Server has no .app bundle by design (background service, no user"
echo "interface) - run it directly from here, or copy the server/ folder"
echo "wherever you want it to live:"
echo "    ./server/server.app/Contents/MacOS/server &"
echo ""
echo "NOTE: these builds aren't code-signed or notarized, so Gatekeeper"
echo "will likely block the first launch of each app. Either right-click"
echo "the app in Finder and choose Open once, or run:"
echo "    xattr -cr \"/Applications/Julinote Teacher.app\""
echo "(repeat for each app) to clear the quarantine flag."
EOF
chmod +x dist/install.sh

echo "==> Done. Run: bash dist/install.sh"
