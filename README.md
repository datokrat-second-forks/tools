# tools

A personal collection of small command-line tools. Each tool lives in its own
directory with its own `README.md`.

Note: I'm using these inside a heavily restrained sandbox, and they were developed using an LLM. Use at your own risk.

## Tools

| Tool | Description |
| --- | --- |
| [`tmgr`](tmgr/) | A small tmux session manager: fuzzy-switch between sessions with `fzf` (most-recently-used first), attach by name, and remove stale ones; tracks each with a `.session` file (creation time + description) and an optional `.sessionlog`. |
| [`cresume`](cresume/) | Fuzzy-resume a Claude Code session: an `fzf` picker over every non-running session on disk (all projects, most-recently-active first, with a preview of the conversation's tail) that runs `claude --resume <id>` in the session's own directory. |
| [`diffkit`](diffkit/) | Three composable tools for Git diffs: `structured-diff` emits a diff as JSON, `filter-diff` keeps/drops changed lines by pattern, and `render-diff` turns the result into a unified-view HTML page. |
| [`floodgate`](floodgate/) | Review a branch diff in the browser: serves an HTML diff with per-hunk accept/reject/skip buttons, persists marks to a `.review` file so reviews are resumable, and supports bulk-marking via diffkit's `filter-diff`. |
| [`diffscope`](diffscope/) | Inspect a diff in the browser: pick the repository and the before/after sides (branches, tags, commits, index, working tree) in the page; two-dot, three-dot, or a side-by-side three-way view of how each side changed since the merge-base; file tree, path filter, ignore-whitespace, and word-level highlighting. |
| [`leansnip`](leansnip/) | Manage VSCode Lean 4 snippets from a single git repo: keeps `lean4.json` in a repo you own and symlinks it into each installed editor's user-snippets dir, so the repo stays the source of truth while VSCode edits write straight back. |
| [`lean-infoview-cors`](lean-infoview-cors/) | Patch the Lean 4 VS Code extension's bundled `extension.js` to add `crossorigin="anonymous"` to the InfoView stylesheet link, so the InfoView renders styled under code-server. Idempotent; reapply after each extension upgrade. |
| [`scion`](scion/) | Describe a stack of Git branches as labeled ranges (substrate / essence / computed) in a `.scions/` manifest; inspect, health-check, and edit them, then `apply` one scion's essence onto another, one reviewable step at a time. |
| [`cimgr`](cimgr/) | Helpers for complex Lean 4 CI tasks: `stats lean4 [commit]` reports a lean4 commit's merge base with master, the most recent nightly release it's based on, the newest such nightly that also has a mathlib4 nightly-testing release (with its commit), and the newest that has a reference-manual build. All via the GitHub API — no local clones needed. |
| [`impgraph`](impgraph/) | Analyze the Lean 4 module import graph straight from the source tree: `impact` models adding/removing an `import` (closure growth, cycle detection, downstream footprint), distinguishing build-order edges from `public import` visibility; plus `closure`, `path`, and `importers`. |
| [`lowprio`](lowprio/) | Cap the total memory that unimportant jobs may use: runs commands in one cgroup v2 group with a hard `memory.max` ceiling (default 70% of the machine's allowance) so a runaway `lake build` is killed in milliseconds instead of freezing the box in reclaim thrash; `--high` throttling stays off because it stalls forever without swap. |
| [`statusline`](statusline/) | A Claude Code status line: `user@host:cwd` like the default `PS1`, plus the 7-day rate-limit usage (color-coded) and time until reset. `install.sh` copies it into `~/.claude` and asks before overwriting an existing one. |
| [`session-backup`](session-backup/) | Keep Claude Code transcripts beyond `cleanupPeriodDays`: a `SessionStart` hook mirrors `~/.claude/projects` with rsync (never deleting) into `~/claude-session-backups/mirror`. `install.sh` backs up `settings.json` and adds the hook idempotently. |
| [`as-socket`](as-socket/) | Expose a command's TCP port on a Unix socket for as long as the command runs: `as-socket 8083 app.sock -- cmd...` forwards socket connections to `localhost:8083`, removes the socket when the command exits, and passes on its exit status. |
| [`tmux-osc52-screen`](tmux-osc52-screen/) | Copy from tmux to the local clipboard when tmux runs inside GNU screen: a tmux hook sends the OSC 52 sequence in 76-character DCS pieces, which screen forwards. `install.sh` backs up `~/.tmux.conf` and writes a managed block idempotently. |

## Layout

```
tools/
├── README.md        # this file
└── <tool>/          # one directory per tool
    ├── README.md     # how to install and use that tool
    └── ...           # the tool's script(s)
```

## Adding a tool

Create a new directory named after the tool, drop the script(s) in it, and add a
`README.md` describing how to install and use it. Then list it in the **Tools**
table above.
