#!/usr/bin/env bash
# Put lowprio on your PATH by appending a line to ~/.bashrc — but only once.
set -euo pipefail

# Directory holding this script (and the lowprio executable next to it).
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BASHRC="${HOME}/.bashrc"
LINE="export PATH=\"\$PATH:${DIR}\""

# Build the thrash watchdog (a static C binary) next to the script.
make -C "$DIR" lowprio-watch

if [ -f "$BASHRC" ] && grep -qF "$DIR" "$BASHRC"; then
    echo "lowprio already on your PATH via $BASHRC — nothing to do."
    exit 0
fi

printf '\n# Added by lowprio install.sh\n%s\n' "$LINE" >> "$BASHRC"
echo "Added lowprio to your PATH in $BASHRC."
echo "Run 'source $BASHRC' (or open a new shell), then try: lowprio --help"
