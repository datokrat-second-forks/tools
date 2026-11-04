#!/usr/bin/env bash
# Register backup-sessions.sh as a SessionStart hook in ~/.claude/settings.json.
# Backs up settings.json first, adds the hook only if it is not there yet, and
# writes the new file atomically (temp file + rename), so a failure leaves the
# old settings intact. Then runs one backup, so later hook runs are incremental.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="${DIR}/backup-sessions.sh"
SETTINGS="${HOME}/.claude/settings.json"
COMMAND="bash ${SCRIPT}"

chmod +x "$SCRIPT"
mkdir -p "$(dirname "$SETTINGS")"
[ -e "$SETTINGS" ] || echo '{}' > "$SETTINGS"

BACKUP="${SETTINGS}.bak-$(date +%Y%m%d-%H%M%S)"
cp -p "$SETTINGS" "$BACKUP"
echo "Backed up $SETTINGS to $BACKUP."

python3 - "$SETTINGS" "$COMMAND" <<'PY'
import json, os, sys, tempfile

path, command = sys.argv[1], sys.argv[2]
with open(path) as f:
    settings = json.load(f)

groups = settings.setdefault("hooks", {}).setdefault("SessionStart", [])
if any(h.get("command") == command for g in groups for h in g.get("hooks", [])):
    print("SessionStart hook already present - settings unchanged.")
    sys.exit(0)

groups.append({
    "matcher": "startup|resume",
    "hooks": [{"type": "command", "command": command}],
})

fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".settings-", suffix=".json")
with os.fdopen(fd, "w") as f:
    json.dump(settings, f, indent=2)
    f.write("\n")
os.chmod(tmp, os.stat(path).st_mode & 0o777)
os.replace(tmp, path)
print(f"Added SessionStart hook to {path}: {command}")
PY

echo "Running a first backup (later runs only copy changes)..."
bash "$SCRIPT"
echo "Done: ${CLAUDE_SESSION_BACKUP_DIR:-${HOME}/claude-session-backups/mirror}"
