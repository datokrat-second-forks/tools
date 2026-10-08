# cresume — fuzzy-resume a Claude Code session

`cresume` opens an `fzf` picker over **every** Claude Code session on disk
(all projects under `~/.claude/projects/`, not just the current directory),
leaves out the ones that are running right now, and resumes the one you pick
with `claude --resume <id>`, started in the session's own directory. You can
run it from anywhere.

It's a single self-contained Python 3.11+ script — no third-party packages.

## Install

Run the bundled script, which adds this directory to your `PATH` via `~/.bashrc`
(idempotent — it won't add a duplicate line if already present):

```sh
./install.sh
source ~/.bashrc   # or open a new shell
```

Or symlink the script onto your `PATH` yourself:

```sh
ln -s "$PWD/cresume/cresume" ~/.local/bin/cresume   # run from the repo root
```

Requirements:

- `claude` (required)
- `fzf` (recommended; `cresume` falls back to a numbered list without it)

## Usage

```sh
cresume                       # pick a session, resume it in its directory
cresume --query lean4         # pre-fill the fzf search
cresume -- --fork-session     # arguments after `--` go to claude
cresume --print               # print "<id>\t<dir>" of the pick instead of resuming
```

Like `tmgr a`, the list is sorted **most-recently-active first** (by the
transcript's modification time), and each row starts with a compact age column
(`16s`, `2m`, `1h`, `3d`). Then come the session's directory and its title: the
name you gave it (`/rename`), otherwise Claude's generated title, otherwise the
first prompt. The directory and title are both searchable. The preview pane
shows the session id, directory, git branch, created time, prompt count and
transcript size. It also shows the first prompt and the last few messages, so
you can see where the conversation left off.

`cresume` replaces itself with `claude` (via `exec`), so `claude` runs in the
session's directory, but your shell's own directory does not change.
Cancelling the picker exits with status 1.

## How it finds things

- **Sessions** are the `~/.claude/projects/<project>/<id>.jsonl` transcripts.
  A transcript without any messages is skipped. `$CLAUDE_CONFIG_DIR` replaces
  `~/.claude` if it is set, as it does for `claude` itself.
- **Running sessions** are found through `~/.claude/sessions/<pid>.json`, which
  each `claude` process writes. These files stay after the process ends, so an
  entry only counts if its pid is alive and that process's start time matches
  the recorded `procStart` (pids get reused). A process in another pid
  namespace can't be seen, so its session is listed as not running.
- **The directory to resume from**: `claude --resume` only finds a session in
  the project directory of its cwd, so `cresume` picks the directory that maps
  to the folder the transcript is in. That is normally the directory where the
  session started (a later `cd` inside the session doesn't move it). If the
  session was relocated to another directory, it is the new directory.
  If that directory no longer exists, `cresume` says so and stops.

## Tests

```sh
python3 test_cresume.py     # or: python3 -m unittest -v
```
