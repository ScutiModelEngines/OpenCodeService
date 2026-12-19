#!/usr/bin/env bash
# Installs or updates the OpenCode CLI on Linux (no Node needed) and copies the tier config.
# usage: ./install.sh
set -euo pipefail
cd "$(dirname "$0")"

curl -fsSL https://opencode.ai/install | bash

cfg="$HOME/.config/opencode"
mkdir -p "$cfg"
if [ -e "$cfg/opencode.json" ]; then
  echo "$cfg/opencode.json exists. Not overwritten. Merge opencode.json by hand."
else
  cp opencode.json "$cfg/opencode.json" && echo "Copied tier config."
fi
echo "Open a new shell, then run: opencode --version"
