# diffscope — inspect a Git diff interactively in your browser

`diffscope` serves a single-page diff viewer on a local HTTP server. Everything
is chosen in the page: the repository, the **before** and **after** sides, and
how to compare them. The page looks like [floodgate](../floodgate/), but it only
shows diffs. It has no review marks and writes no state into the repository.

```sh
diffscope                                   # this repo: HEAD vs the working tree
diffscope main feature                      # open with a pair preselected
diffscope -C ~/src/lean4 --three-way master my-branch
```

It reuses diffkit's git-diff parser ([`_diffcommon.py`](../diffkit/)). It is a
Python 3.11+ script with no third-party packages (the server is `http.server`),
plus a static `diffscope.html` next to it.

## In the page

- **repo**: type a path. It autocompletes directories (git repos are marked)
  and offers recently opened repositories. Press <kbd>Enter</kbd> or **Open**.
- **before / after**: any revision `git rev-parse` understands (`main`,
  `v1.2`, `HEAD~3`, a SHA, …), or the two special sides `(working tree)` and
  `(index)`. As you type, a dropdown searches *all* branches, remote branches
  and tags (newest first), plus recent commits by SHA or subject. Terms
  match in any order: `down green` finds `origin/downstream-green`. A typed
  revision expression such as `HEAD~3` is resolved and shown first. Use
  <kbd>↑</kbd>/<kbd>↓</kbd> and <kbd>Enter</kbd> to pick, <kbd>Esc</kbd> to
  close. **⇄** swaps the two sides.
- **mode**:
  - **three-dot** (default): what *after* introduces since its merge-base with
    *before*, like a GitHub pull request. With a non-commit side, the
    merge-base is taken with `HEAD`.
  - **two-dot**: compares the two sides directly.
  - **three-way**: a side-by-side view of how each side changed relative to
    their merge-base. The left pane is merge-base → before and the right pane
    is merge-base → after. Rows are aligned by merge-base line. Only places
    where the two tips differ are shown, so a change both sides made
    identically is hidden. Each region is labeled *before only*, *after only*,
    or *both changed* (overlapping edits, i.e. likely conflicts). Needs a
    commit on both sides.
- **context**: 3 / 10 / 25 lines, or the full file.
- **ignore whitespace**: passes `-w` to git.
- **untracked**: when one side is the working tree, include untracked
  (non-ignored) files. This is capped at 500 files.
- **exclude**: space-separated paths that git leaves out of the diff
  entirely, so they cost no time and don't count in the totals. Useful for
  generated trees such as Lean's `stage0`. A plain term is a path relative to
  the repo root (`stage0`, `tests/lean/run/`). A term with `*`, `?` or `[`
  is a git glob, where `**` crosses directories (`**/stage0`, `*.olean`). A
  term starting with `:` is passed to git as a raw pathspec. Hover a
  directory in the file tree and click **exclude** to add it. The list is
  remembered per repository in `$XDG_STATE_HOME/diffscope/repos.json`, so
  lean4 keeps excluding `stage0` the next time you open it. It applies to
  every mode and to untracked files. A rename into or out of an excluded
  path appears as a plain add or delete.
- **filter**: space-separated terms matched against file paths. A plain term
  is a substring match; a term with `*`, `?` or `**` is a glob anchored at a
  path-component boundary (`*.py`, `src/**/*.c`). Prefix a term with `!` to
  exclude matches.
- Changed words within a modified line are highlighted, like on GitHub.
- The **file tree** on the left shows each file's status and +/− counts.
  Click to jump; click a directory to fold it.
- Keys: <kbd>j</kbd>/<kbd>k</kbd> next/previous file, <kbd>/</kbd> focus the
  filter.

The current selection is kept in the URL, so reload and bookmarks work. Files
over 1500 rows start collapsed, and file bodies are rendered lazily as you
scroll, so large diffs stay responsive.

## Install

```sh
./install.sh          # adds this directory to PATH via ~/.bashrc (idempotent)
```

Or symlink `diffscope/diffscope` onto your `PATH` (`diffscope.html` is found
next to the real file). diffkit must sit next to this directory (`../diffkit`)
or have `structured-diff` on your `PATH`.

## Options

```
diffscope [-C DIR] [--two-dot | --three-way] [--host HOST] [-p PORT] [--no-open]
          [-x PATHS] [--socket PATH [--socket-mode MODE]] [BEFORE [AFTER]]
```

| Option | Meaning |
| --- | --- |
| `BEFORE`, `AFTER` | initial sides (default `HEAD` and `(working tree)`) |
| `-C, --directory DIR` | initial repository (default: cwd) |
| `--two-dot` / `--three-way` | initial mode (default: three-dot) |
| `-x, --exclude PATHS` | initial exclude list (default: the one remembered for the repository) |
| `--host HOST` | address to bind (default `127.0.0.1`; `0.0.0.0` for access from outside a container) |
| `-p, --port N` | port (default 8766, the next few are tried if busy) |
| `--no-open` | don't open a browser |
| `--socket PATH` | listen on a unix domain socket instead of TCP (for a reverse proxy in front); excludes `--host`/`--port`, never opens a browser |
| `--socket-mode MODE` | octal permissions of the socket file (default `600`) |

### Behind a reverse proxy (unix socket)

This works like code-server's `socket:` / `socket-mode:` settings:

```sh
diffscope --socket ~/.local/share/diffscope/diffscope.sock --socket-mode 600
```

The socket is created with the requested mode from the start, so it is never
briefly more open. A stale socket left by a crashed server is replaced. A live
one, or a non-socket file at that path, is an error. The file is removed on
Ctrl-C or SIGTERM. In socket mode, the socket's file permissions are the access
control, so the `Host` check below is skipped. Requests carry whatever Host the
proxy forwards.

The page calls the API by relative URL, and the server matches routes by
suffix. So the proxy may mount it under a prefix such as `/diffscope/`, with or
without stripping the prefix. The page URL must end in `/`.

Recently opened repositories are stored in
`$XDG_STATE_HOME/diffscope/recent.json` (default `~/.local/state/…`).

**Security.** The server has no authentication, and the page can open any
repository the user can read. On a loopback address it rejects requests whose
`Host` header isn't `localhost`/`127.0.0.1`/`[::1]`, which guards against
DNS rebinding. Revisions are resolved with `git rev-parse --end-of-options`
before use, so a typed rev can't smuggle options into git. Only bind a
non-loopback address on a trusted network.

## API

The page talks to a small JSON API, which is handy for scripting:

| Endpoint | Returns |
| --- | --- |
| `/api/repo?repo=PATH` | root, HEAD, remembered exclude list |
| `/api/revs?repo=PATH&q=QUERY` | ranked revision suggestions (`items`, `total`) |
| `/api/diff?repo=&before=&after=&mode=&ctx=&ws=&untracked=&exclude=` | two-way: diffkit file records with `adds`/`dels` and intra-line `hl` spans. three-way: per-file `regions` of aligned `[left, right]` cell rows |
| `/api/complete?path=PREFIX` | directory completions |
| `/api/recent` | recently opened repositories |

## Tests

```sh
python3 test_diffscope.py        # or: python3 -m unittest -v
```

The suite covers intra-line highlighting and the three-way region logic,
including a randomized property test: every line where the tips differ is
shown, and each pane reads as a contiguous slice of the merge-base and of its
side. Integration tests run the backends and the HTTP API against real
throwaway git repos.
