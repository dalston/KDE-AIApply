#!/usr/bin/env bash
# Uninstall aia. Removes the package, console script, venv and (only with
# explicit confirmation) user config/state. Never deletes user data silently.
# Usage: ./scripts/uninstall.sh [--yes-remove-data] [--keep-config]
set -euo pipefail
REMOVE_DATA=false
KEEP_CONFIG=false
for arg in "$@"; do
  case "$arg" in
    --yes-remove-data) REMOVE_DATA=true ;;
    --keep-config) KEEP_CONFIG=true ;;
    *) echo "unknown arg: $arg" >&2; exit 2 ;;
  esac
done

PREFIX="${PREFIX:-$HOME/.local}"
VENV="$PREFIX/share/aia/venv"

rm -f "$PREFIX/bin/aia"
rm -rf "$VENV"
# Remove the pip-installed package if a venv still exists elsewhere.
python3 -m pip uninstall -y ai-apply 2>/dev/null || true

# systemd user unit (Slice 3, may not exist yet)
systemctl --user stop aiad.service 2>/dev/null || true
systemctl --user disable aiad.service 2>/dev/null || true
rm -f "$HOME/.config/systemd/user/aiad.service"

# Dolphin / Plasmoid files (Slice 4, may not exist yet)
rm -f "$HOME/.local/share/kio/servicemenus/aia-dolphin.desktop"
rm -rf "$HOME/.local/share/plasma/plasmoids/org.kde.aia"

if [ "$REMOVE_DATA" = true ]; then
  if [ "$KEEP_CONFIG" = false ]; then
    rm -rf "$HOME/.config/aia"
  fi
  # Sessions / audit logs / generated scripts. Ask once more, loudly.
  read -r -p "Delete ~/.local/share/aia (sessions, logs, generated scripts)? [y/N] " ans
  case "$ans" in
    y|Y) rm -rf "$HOME/.local/share/aia" ;;
    *) echo "kept ~/.local/share/aia" ;;
  esac
else
  echo "kept: ~/.config/aia and ~/.local/share/aia"
  echo "to remove them too, re-run with --yes-remove-data"
fi
echo "uninstalled aia"
