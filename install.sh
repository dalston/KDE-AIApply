#!/usr/bin/env bash
# Install aia (Slice 1+2, CLI first) into a venv and link the console script.
# Usage: ./install.sh [--system]   (default: ~/.local, venv in ~/.local/share/aia/venv)
set -euo pipefail
PREFIX="${PREFIX:-$HOME/.local}"
VENV="$PREFIX/share/aia/venv"
REPO="$(cd "$(dirname "$0")" && pwd)"

python3 --version
python3 -m venv "$VENV" 2>/dev/null || python3 -m venv --without-pip "$VENV"
"$VENV/bin/python" -m pip install --upgrade pip -q
"$VENV/bin/python" -m pip install -e "$REPO" -q
mkdir -p "$PREFIX/bin" "$HOME/.config/aia" "$HOME/.local/share/aia"
ln -sf "$VENV/bin/aia" "$PREFIX/bin/aia"
if [ ! -f "$HOME/.config/aia/config.toml" ]; then
  cp "$REPO/config.example.toml" "$HOME/.config/aia/config.toml"
  echo "config: created ~/.config/aia/config.toml (edit it for vaults/model)"
fi
echo "installed: $PREFIX/bin/aia"
echo "check: aia --version && aia doctor"
echo "uninstall: ./scripts/uninstall.sh"
