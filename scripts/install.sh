#!/usr/bin/env bash
# Install Clicky for the current user. No root needed.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PREFIX="${PREFIX:-$HOME/.local}"

mkdir -p "$PREFIX/bin" "$HOME/.local/share/applications" "$HOME/.config/systemd/user"

# GTK bindings are the one hard requirement Clicky cannot install for itself.
if ! python3 -c "import gi" 2>/dev/null; then
  echo "PyGObject is missing. Install it first:"
  echo "  Debian/Ubuntu : sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-3.0"
  echo "  Fedora        : sudo dnf install python3-gobject gtk3"
  echo "  Arch          : sudo pacman -S python-gobject gtk3"
  exit 1
fi

ln -sf "$HERE/bin/clicky" "$PREFIX/bin/clicky"
sed "s|Exec=clicky|Exec=$PREFIX/bin/clicky|" "$HERE/share/clicky.desktop" \
  > "$HOME/.local/share/applications/clicky.desktop"
cp "$HERE/share/clicky.service" "$HOME/.config/systemd/user/clicky.service"

echo "Installed:"
echo "  $PREFIX/bin/clicky"
echo "  ~/.local/share/applications/clicky.desktop"
echo "  ~/.config/systemd/user/clicky.service   (systemctl --user enable --now clicky)"
echo
echo "Next:  clicky check"
echo "Voice: $HERE/scripts/install-voice.sh"
