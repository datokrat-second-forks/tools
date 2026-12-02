#!/usr/bin/env bash
# Put as-socket on your PATH by appending a line to ~/.bashrc — but only once.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BASHRC="${HOME}/.bashrc"
LINE="export PATH=\"\$PATH:${DIR}\""

chmod +x "${DIR}/as-socket"

if [ -f "$BASHRC" ] && grep -qF "$DIR" "$BASHRC"; then
    echo "as-socket already on your PATH via $BASHRC — nothing to do."
    exit 0
fi

printf '\n# Added by as-socket install.sh\n%s\n' "$LINE" >> "$BASHRC"
echo "Added as-socket to your PATH in $BASHRC."
echo "Run 'source $BASHRC' (or open a new shell), then try: as-socket --help"
