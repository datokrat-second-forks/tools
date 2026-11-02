#!/usr/bin/env bash
# Copy statusline-command.sh into ~/.claude. Unlike the other tools' install
# scripts, this does not touch PATH: Claude Code runs the script via the
# statusLine setting in ~/.claude/settings.json.
set -euo pipefail

# Directory holding this script (and statusline-command.sh next to it).
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="${DIR}/statusline-command.sh"
DEST_DIR="${HOME}/.claude"
DEST="${DEST_DIR}/statusline-command.sh"
SETTINGS="${DEST_DIR}/settings.json"

if [ -e "$DEST" ]; then
    if cmp -s "$SRC" "$DEST"; then
        echo "$DEST is already up to date — nothing to do."
        exit 0
    fi
    if [ ! -t 0 ]; then
        echo "$DEST already exists and stdin is not a terminal — aborting." >&2
        exit 1
    fi
    echo "$DEST already exists and differs from $SRC."
    while true; do
        read -r -p "[a]bort or [o]verwrite? " answer
        case "$answer" in
            a|A|abort)     echo "Aborted; $DEST left unchanged."; exit 1 ;;
            o|O|overwrite) break ;;
            *)             echo "Please answer 'a' or 'o'." ;;
        esac
    done
fi

mkdir -p "$DEST_DIR"
cp "$SRC" "$DEST"
echo "Installed $DEST."

if ! { [ -f "$SETTINGS" ] && grep -q '"statusLine"' "$SETTINGS"; }; then
    echo "Note: $SETTINGS has no statusLine entry yet. Add:"
    echo '  "statusLine": { "type": "command", "command": "bash ~/.claude/statusline-command.sh" }'
fi
