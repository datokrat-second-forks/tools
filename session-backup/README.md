# session-backup

Claude Code deletes session transcripts in `~/.claude/projects` once they are
older than `cleanupPeriodDays` (default 30). `session-backup` keeps a copy that
only grows: each time a Claude Code session starts or resumes, a
`SessionStart` hook mirrors `~/.claude/projects` with `rsync -a` into
`~/claude-session-backups/mirror`. Because rsync runs without `--delete`, a
transcript that the cleanup removes stays in the mirror.

## Install

```
$ ~/tools/session-backup/install.sh
```

The installer:

1. copies `~/.claude/settings.json` to `settings.json.bak-<timestamp>`;
2. adds this hook unless an identical one is already there (so re-running is safe):
   ```json
   "hooks": { "SessionStart": [ { "matcher": "startup|resume",
     "hooks": [ { "type": "command",
                  "command": "bash /root/tools/session-backup/backup-sessions.sh" } ] } ] }
   ```
   It writes the new settings to a temp file and renames it over the old one,
   so a failure cannot leave a truncated `settings.json`;
3. runs one backup, so the first hook run is already incremental.

The hook calls the script in this directory, not a copy, so edits here take
effect at the next session start.

## Behavior

- **Silent and harmless:** the script prints nothing (a `SessionStart` hook's
  stdout is added to Claude's context) and always exits 0.
- **One run at a time:** it takes a `flock` on `mirror.lock`. When several
  sessions start at once, the others skip their run instead of waiting.
- **Errors** from rsync go to `~/claude-session-backups/mirror.log` with a timestamp.
- **Another location:** set `CLAUDE_SESSION_BACKUP_DIR` (for example in the
  `env` block of `settings.json`) to mirror somewhere else.

To restore a session, copy its `.jsonl` file from the mirror back to the same
path under `~/.claude/projects`.

## Uninstall

Delete the `SessionStart` entry from `~/.claude/settings.json`, or restore one
of the `settings.json.bak-*` files.
