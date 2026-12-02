#!/usr/bin/env bash
# Register tmux-osc52-screen in ~/.tmux.conf. Backs up the file first, removes
# an earlier block of this installer (and the lines of the original copy-paste
# recipe), appends a fresh block, and writes the file atomically. If a tmux
# server is running, it also applies the two settings to that server.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="${DIR}/tmux-osc52-screen"
CONF="${HOME}/.tmux.conf"
BEGIN="# BEGIN tmux-osc52-screen (managed by ${DIR}/install.sh)"
END="# END tmux-osc52-screen"
OVERRIDE=',screen*:Ms@'
HOOK="run-shell -b \"${SCRIPT}\""

case "$SCRIPT" in
    *\"*|*\'*) echo "install.sh: the path $SCRIPT contains a quote; tmux.conf cannot hold it safely." >&2; exit 1 ;;
esac

chmod +x "$SCRIPT"
[ -e "$CONF" ] || : > "$CONF"

BACKUP="${CONF}.bak-$(date +%Y%m%d-%H%M%S)"
cp -p "$CONF" "$BACKUP"
echo "Backed up $CONF to $BACKUP."

TMP="$(mktemp "${CONF}.XXXXXX")"
trap 'rm -f "$TMP"' EXIT
# Drop the managed block, and the three lines of the copy-paste recipe.
awk -v begin="# BEGIN tmux-osc52-screen" -v end="$END" '
    index($0, begin) == 1 { skip = 1; next }
    skip && $0 == end     { skip = 0; next }
    skip                  { next }
    $0 == "# Clipboard through screen: stop tmux'"'"'s own one-piece OSC 52, send a split one from a hook" { next }
    $0 == "set -as terminal-overrides '"'"',screen*:Ms@'"'"'" { next }
    /^set-hook .*after-load-buffer.*tmux-osc52-screen/ { next }
    { print }
' "$CONF" > "$TMP"
# Remove trailing blank lines, so repeated runs do not pile them up.
sed -i -e ':a' -e '/^\n*$/{$d;N;ba' -e '}' "$TMP"
{
    [ -s "$TMP" ] && echo
    echo "$BEGIN"
    echo "# Clipboard through screen: tmux must not send its own one-piece OSC 52;"
    echo "# the hook sends a split one that screen passes on."
    echo "set -as terminal-overrides '${OVERRIDE}'"
    echo "set-hook -g after-load-buffer '${HOOK}'"
    echo "$END"
} >> "$TMP"
chmod --reference="$CONF" "$TMP"
mv "$TMP" "$CONF"
trap - EXIT
echo "Wrote the tmux-osc52-screen block to $CONF."

if command -v tmux >/dev/null && tmux info >/dev/null 2>&1; then
    if ! tmux show -gv terminal-overrides | grep -qxF "${OVERRIDE#,}"; then
        tmux set -as terminal-overrides "$OVERRIDE"
    fi
    tmux set-hook -g after-load-buffer "$HOOK"
    echo "Applied the settings to the running tmux server."
    echo "Detach and reattach each client inside screen, so that tmux reads the new terminal override."
else
    echo "No tmux server is running. The next tmux server reads $CONF."
fi
