#!/usr/bin/env bash
# Julinote - build_linux.sh
# Builds all four Julinote apps with PyInstaller for Linux, and lays out
# a simple portable install under dist/ plus .desktop launchers and an
# install script. No .deb/AppImage packaging - a plain portable build
# was the chosen scope (see build.ps1 for the Windows equivalent, which
# does produce a full installer via Inno Setup - Linux intentionally
# stays simpler).
#
#   bash installer/build_linux.sh
#
# Must be run ON a Linux machine - PyInstaller cannot cross-compile from
# Windows/macOS, so this can't be produced from the Windows dev machine
# this project is otherwise built on.
#
# Requires: python3 + pip, and Tk (not a pip package - install via your
# distro's package manager), e.g. on Debian/Ubuntu:
#   sudo apt install python3-tk
# For the ICT receiver's system tray icon to actually appear, your
# desktop environment needs AppIndicator support (GNOME needs an
# extension for this; KDE/XFCE/most others work out of the box) - see
# https://github.com/moses-palmer/pystray#linux. The app still runs
# without it, just without the tray icon (receiver.py already handles
# pystray being unavailable - see its _TRAY_OK check).
#
# Deliberately avoids bash-4+-only syntax (associative arrays, ${var^}
# case conversion) so it also runs unmodified under macOS's stock old
# bash, in case anyone points it there by mistake.

set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
ROOT="$(pwd)"

echo "==> Installing Python dependencies..."
python3 -m pip install -r requirements.txt

echo "==> Cleaning previous build/dist output..."
rm -rf build dist

for name in server teacher receiver student; do
    echo "==> Building $name ..."
    # --windowed suppresses a terminal window for the GUI apps; on Linux
    # this has no real effect on the binary itself (no PE/console-
    # subsystem concept like Windows), so applying it uniformly is
    # harmless for server.py too.
    #
    # PyInstaller has no --icon support on Linux (an ELF binary carries
    # no icon resource the way Windows PE / macOS .app bundles do) - the
    # .desktop launcher's Icon= line below is what actually shows the
    # icon in application menus/taskbars instead.
    python3 -m PyInstaller --name "$name" --noconfirm --clean \
        --windowed \
        --add-data "$ROOT/assets:assets" \
        "$name.py"
done

echo "==> Writing .desktop launchers..."
mkdir -p dist/desktop

write_desktop() {
    id="$1"; display_name="$2"; comment="$3"
    cat > "dist/desktop/julinote-$id.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=$display_name
Comment=$comment
Exec=$HOME/.local/share/julinote/$id/$id
Icon=$HOME/.local/share/julinote/assets/icons/julinote.png
Terminal=false
Categories=Office;
EOF
}

write_desktop teacher  "Julinote Teacher"      "Julinote teacher app"
write_desktop receiver "Julinote ICT Receiver" "Julinote ICT receiver"
write_desktop student  "Julinote Student"      "Julinote student app"
# No launcher for "server" - it's meant to run in the background (a
# terminal or a systemd --user service), not double-clicked from an
# application menu - see install.sh's printed instructions.

cat > dist/install.sh <<'EOF'
#!/usr/bin/env bash
# Copies the apps build_linux.sh just built into ~/.local/share/julinote
# and installs the desktop launchers so Teacher/ICT Receiver/Student show
# up in your application menu. Run this from the dist/ folder.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

INSTALL_DIR="$HOME/.local/share/julinote"
mkdir -p "$INSTALL_DIR"
for app in server teacher receiver student; do
    if [ -d "$app" ]; then
        rm -rf "$INSTALL_DIR/$app"
        cp -r "$app" "$INSTALL_DIR/"
    fi
done
rm -rf "$INSTALL_DIR/assets"
cp -r ../assets "$INSTALL_DIR/assets"

mkdir -p "$HOME/.local/share/applications"
cp desktop/*.desktop "$HOME/.local/share/applications/"
command -v update-desktop-database >/dev/null 2>&1 && \
    update-desktop-database "$HOME/.local/share/applications" || true

echo "Installed to $INSTALL_DIR"
echo "Teacher / ICT Receiver / Student are now in your application menu."
echo ""
echo "Server has no launcher by design (background service, no window) -"
echo "run it manually:"
echo "    $INSTALL_DIR/server/server &"
echo "or set up a systemd --user service if you want it to survive logout."
EOF
chmod +x dist/install.sh

echo "==> Done. Run: bash dist/install.sh"
