# statusline

A status line for Claude Code. It mirrors the default Debian `PS1`
(`user@host:cwd`, with `~` for `$HOME`) and appends the 7-day rate-limit
usage, colored green / yellow / red at 50% and 80%, plus the time until the
window resets.

The usage part only shows on subscription auth; with an API key Claude Code
sends no `rate_limits` block and the script prints the prompt part alone.

## Install

```sh
./install.sh
```

This copies `statusline-command.sh` to `~/.claude/statusline-command.sh`. If
that file already exists and differs, the script asks whether to abort or to
overwrite it. Unlike the other tools, nothing is added to your `PATH`.

Claude Code runs the script through this entry in `~/.claude/settings.json`;
`install.sh` reminds you if it is missing:

```json
"statusLine": { "type": "command", "command": "bash ~/.claude/statusline-command.sh" }
```

## Editing

The copy in this directory is the source of truth. After editing it, rerun
`./install.sh` and choose overwrite.

## Requirements

`bash` and `python3` (for parsing the JSON that Claude Code sends on stdin).
