#!/bin/sh
# offpilot installer for macOS and Linux.
#   curl -fsSL https://raw.githubusercontent.com/muhammadaminadd/offpilot/main/install.sh | sh
set -eu

REPO="https://github.com/muhammadaminadd/offpilot"
SOURCE="${OFFPILOT_SOURCE:-https://github.com/muhammadaminadd/offpilot/archive/refs/heads/main.zip}"

say() { printf '\033[1;36m==>\033[0m %s\n' "$1"; }

if ! command -v uv >/dev/null 2>&1; then
  say "Installing uv (Python package manager from astral.sh)"
  curl -LsSf https://astral.sh/uv/install.sh | sh
  PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
  export PATH
fi

say "Installing offpilot"
uv tool install --force --python 3.12 "$SOURCE"
uv tool update-shell >/dev/null 2>&1 || true

say "Done. Open a new terminal and run:  offpilot"
if ! command -v ollama >/dev/null 2>&1; then
  printf '\nYou also need a local model server. The easiest is Ollama:\n'
  printf '  https://ollama.com/download   then:  ollama pull qwen2.5-coder:7b\n'
fi
