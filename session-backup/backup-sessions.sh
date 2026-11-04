#!/usr/bin/env bash
# Mirror Claude Code's session transcripts (~/.claude/projects) into a backup
# directory with rsync. Meant to run as a SessionStart hook, so it is silent,
# never fails the hook, and skips the run if another one already holds the lock
# (several sessions often start at once).
#
# The mirror only grows: rsync runs without --delete, so a transcript that
# Claude Code's cleanup removes stays in the backup.

SRC="${HOME}/.claude/projects/"
DEST="${CLAUDE_SESSION_BACKUP_DIR:-${HOME}/claude-session-backups/mirror}/"
LOG="${DEST%/}.log"

mkdir -p "$DEST" || exit 0
exec 9>"${DEST%/}.lock" || exit 0
flock -n 9 || exit 0

if ! rsync -a "$SRC" "$DEST" >/dev/null 2>"${LOG}.tmp"; then
    { date -Is; cat "${LOG}.tmp"; } >> "$LOG"
fi
rm -f "${LOG}.tmp"
exit 0
